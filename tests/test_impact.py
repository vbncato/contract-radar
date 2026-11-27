import pytest
from pydantic import ValidationError

from app.models import Manifest, Outcome
from tests.conftest import checks_of, doc, manifest, obj, op, run, step

STRING = {"type": "string"}


def outcomes(workflows, step_id="s1"):
    return [(c.kind, c.subject, c.outcome) for c in checks_of(workflows, step_id)]


# -------------------------------------------------------------- rule A ----

def test_removed_operation_flags_only_the_step_that_calls_it():
    old = doc({"/keep": {"get": op()}, "/gone": {"get": op(), "post": op()}})
    new = doc({"/keep": {"get": op()}, "/gone": {"get": op()}})
    deps = manifest(step(id="caller", method="POST", path="/gone", response_status=None),
                    step(id="other", method="GET", path="/gone", response_status=None),
                    step(id="bystander", method="GET", path="/keep", response_status=None))
    changes, workflows, _ = run(old, new, deps)
    assert [(r.step_id) for r in changes[0].affected_steps] == ["caller"]
    [check] = checks_of(workflows, "caller")  # no extra B/C noise for a removed operation
    assert check.outcome is Outcome.IMPACTED and "replacement operation" in check.action
    assert {c.outcome for c in checks_of(workflows, "other")} == {Outcome.CLEAR}


# -------------------------------------------------------------- rule B ----

ORDERS_OLD = doc({"/orders": {"post": op(request=obj({"customer_id": STRING}, ["customer_id"]))}})
ORDERS_NEW = doc({"/orders": {"post": op(request=obj({"customer_id": STRING, "currency": STRING},
                                                       ["customer_id", "currency"]))}})


def order_step(sends):
    return step(method="POST", path="/orders", response_status=None, sends_request_fields=sends)


def test_new_required_field_not_sent_is_impacted_with_payload_action():
    _, workflows, summary = run(ORDERS_OLD, ORDERS_NEW, manifest(order_step(["customer_id"])))
    impacted = [c for c in checks_of(workflows) if c.outcome is Outcome.IMPACTED]
    assert [c.subject for c in impacted] == ["currency"]
    assert impacted[0].action.startswith("Update the payload: add 'currency'")
    assert summary.impacted == 1


def test_new_required_field_already_sent_is_clear_but_change_stays_listed():
    changes, workflows, summary = run(ORDERS_OLD, ORDERS_NEW, manifest(order_step(["customer_id", "currency"])))
    assert [c.field for c in changes] == ["currency"] and changes[0].affected_steps == []
    assert {c.outcome for c in checks_of(workflows)} == {Outcome.CLEAR}
    assert summary.no_impact == 1


def test_sending_a_child_counts_as_sending_the_required_parent():
    old = doc({"/o": {"post": op(request=obj({"customer": obj({"id": STRING})}))}})
    new = doc({"/o": {"post": op(request=obj({"customer": obj({"id": STRING})}, ["customer"]))}})
    _, workflows, _ = run(old, new, manifest(step(method="POST", path="/o", response_status=None,
                                                   sends_request_fields=["customer.id"])))
    assert {c.outcome for c in checks_of(workflows)} == {Outcome.CLEAR}


@pytest.mark.parametrize("sends,expected", [
    (["customer_id"], Outcome.CLEAR),                         # optional parent not sent -> rule does not apply
    (["customer_id", "shipping.address"], Outcome.IMPACTED),  # parent sent without the new required child
    (["customer_id", "shipping.address", "shipping.country"], Outcome.CLEAR),
])
def test_required_child_of_optional_parent_applies_only_when_parent_is_sent(sends, expected):
    old = doc({"/orders": {"post": op(request=obj({"customer_id": STRING, "shipping": obj(
        {"address": STRING, "country": STRING})}, ["customer_id"]))}})
    new = doc({"/orders": {"post": op(request=obj({"customer_id": STRING, "shipping": obj(
        {"address": STRING, "country": STRING}, ["country"])}, ["customer_id"]))}})
    _, workflows, _ = run(old, new, manifest(order_step(sends)))
    assert workflows[0].outcome is expected


def test_unreadable_request_schema_in_either_version_needs_review():
    composed = doc({"/orders": {"post": op(request={"allOf": [obj({"customer_id": STRING})]})}})
    for old, new in ((ORDERS_OLD, composed), (composed, ORDERS_NEW)):
        _, workflows, _ = run(old, new, manifest(order_step(["customer_id"])))
        [request] = [c for c in checks_of(workflows) if c.kind == "request"]
        assert request.outcome is Outcome.NEEDS_REVIEW and "allOf" in request.reason


def test_declared_sent_field_unknown_to_both_contracts_needs_review():
    _, workflows, _ = run(ORDERS_OLD, ORDERS_NEW, manifest(order_step(["customer_id", "currency", "custmer_name"])))
    reviews = [c.subject for c in checks_of(workflows) if c.outcome is Outcome.NEEDS_REVIEW]
    assert reviews == ["custmer_name"]


# -------------------------------------------------------------- rule C ----

INVOICE_OLD = doc({"/invoices/{id}": {"get": op({
    "200": obj({"invoice": obj({"id": STRING, "total": STRING})}),
    "404": obj({"error": STRING})})}})


def invoice_step(reads, status="200"):
    return step(path="/invoices/{id}", response_status=status, reads_response_fields=reads)


def test_removed_nested_field_impacts_the_reader():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": obj({"id": STRING})}),
                                             "404": obj({"error": STRING})})}})
    changes, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.id", "invoice.total"])))
    assert outcomes(workflows)[1:] == [("response_field", "invoice.id", Outcome.CLEAR),
                                       ("response_field", "invoice.total", Outcome.IMPACTED)]
    assert changes[0].affected_steps[0].step_id == "s1"


def test_removed_parent_impacts_every_child_read_via_the_parent_change():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"summary": STRING}), "404": obj({"error": STRING})})}})
    changes, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.id", "invoice.total"])))
    assert [c.field for c in changes] == ["invoice"]
    impacted = [c for c in checks_of(workflows) if c.outcome is Outcome.IMPACTED]
    assert len(impacted) == 2 and all(c.change_id == changes[0].id for c in impacted)
    assert "parent 'invoice' was removed" in impacted[1].reason


def test_status_codes_are_separate_dependencies():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": obj({"id": STRING, "total": STRING})}),
                                             "404": obj({"message": STRING})})}})
    _, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.total"], "200"),
                                                      {**invoice_step(["error"], "404"), "id": "s404"}))
    assert {c.outcome for c in checks_of(workflows, "s1")} == {Outcome.CLEAR}
    assert Outcome.IMPACTED in {c.outcome for c in checks_of(workflows, "s404")}


def test_vanished_status_gives_one_needs_review_per_step():
    new = doc({"/invoices/{id}": {"get": op({"201": obj({"invoice": obj({"id": STRING})})})}})
    _, workflows, summary = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.id", "invoice.total"])))
    response_checks = [c for c in checks_of(workflows) if c.kind == "response_field"]
    assert len(response_checks) == 1 and response_checks[0].outcome is Outcome.NEEDS_REVIEW
    assert summary.needs_review == 1 and summary.impacted == 0


def test_ref_in_new_contract_needs_review_instead_of_false_removal_or_green():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": {"$ref": "#/components/schemas/I"}}),
                                             "404": obj({"error": STRING})})}})
    changes, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.total"])))
    assert changes == []
    [check] = [c for c in checks_of(workflows) if c.kind == "response_field"]
    assert check.outcome is Outcome.NEEDS_REVIEW and "$ref" in check.reason


def test_ref_in_old_contract_needs_review():
    old = doc({"/invoices/{id}": {"get": op({"200": {"$ref": "#/components/schemas/Envelope"}})}})
    _, workflows, _ = run(old, INVOICE_OLD, manifest(invoice_step(["invoice.total"])))
    assert workflows[0].outcome is Outcome.NEEDS_REVIEW


def test_wildcard_only_status_needs_review():
    new = doc({"/invoices/{id}": {"get": op({"2XX": obj({"invoice": obj({"total": STRING})})})}})
    _, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.total"])))
    [check] = [c for c in checks_of(workflows) if c.kind == "response_field"]
    assert check.outcome is Outcome.NEEDS_REVIEW and "2XX" in check.reason


def test_added_optional_field_does_not_flag_workflow():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": obj({"id": STRING, "total": STRING,
                                                                         "due": STRING})}),
                                             "404": obj({"error": STRING})})}})
    _, workflows, summary = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.total"])))
    assert summary.no_impact == 1 and workflows[0].outcome is Outcome.CLEAR


def test_identical_contracts_report_no_impact_for_every_workflow():
    _, workflows, summary = run(INVOICE_OLD, INVOICE_OLD, manifest(invoice_step(["invoice.total"])))
    assert (summary.impacted, summary.needs_review, summary.no_impact, summary.changes) == (0, 0, 1, 0)


# ------------------------------------------------------ manifest rules ----

def test_unknown_operation_and_stale_field_need_review_without_blocking_others():
    deps = {"workflows": [
        {"id": "a", "name": "A", "steps": [step(id="typo", path="/invoice/{id}", reads_response_fields=["x"])]},
        {"id": "b", "name": "B", "steps": [invoice_step(["invoice.legacy"])]},
        {"id": "c", "name": "C", "steps": [invoice_step(["invoice.total"])]},
    ]}
    _, workflows, summary = run(INVOICE_OLD, INVOICE_OLD, deps)
    assert (summary.needs_review, summary.no_impact) == (2, 1)
    reasons = " ".join(c.reason for w in workflows for s in w.steps for c in s.checks)
    assert "not in the old contract" in reasons and "manifest may be stale" in reasons


def test_duplicate_field_entries_are_deduplicated():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": obj({"id": STRING})}),
                                             "404": obj({"error": STRING})})}})
    changes, workflows, _ = run(INVOICE_OLD, new, manifest(invoice_step(["invoice.total", "invoice.total"])))
    assert len([c for c in checks_of(workflows) if c.kind == "response_field"]) == 1
    assert len(changes[0].affected_steps) == 1


def test_workflows_are_ordered_impacted_then_review_then_clear_and_runs_are_identical():
    new = doc({"/invoices/{id}": {"get": op({"200": obj({"invoice": obj({"id": STRING})}),
                                             "404": obj({"error": STRING})})}})
    deps = {"workflows": [
        {"id": "clear", "name": "Clear", "steps": [invoice_step(["invoice.id"])]},
        {"id": "review", "name": "Review", "steps": [invoice_step(["nope"])]},
        {"id": "hit", "name": "Hit", "steps": [invoice_step(["invoice.total"])]},
    ]}
    first = run(INVOICE_OLD, new, deps)
    second = run(INVOICE_OLD, new, deps)
    assert [w.id for w in first[1]] == ["hit", "review", "clear"]
    assert [w.model_dump() for w in first[1]] == [w.model_dump() for w in second[1]]


@pytest.mark.parametrize("deps,fragment", [
    ({"workflows": [{"id": "x", "name": "X", "steps": [step()]}, {"id": "x", "name": "Y", "steps": [step()]}]},
     "duplicate workflow id 'x'"),
    (manifest(step(), step()), "duplicate step id 's1'"),
    (manifest(step(method="FETCH")), "not an HTTP method"),
    (manifest(step(reads_response_fields=["items[0].id"])), "array segments"),
    (manifest(step(response_status="2XX")), "explicit HTTP status code"),
    (manifest(step(response_status=None, reads_response_fields=["a"])), "response_status is required"),
])
def test_structural_manifest_errors_are_rejected(deps, fragment):
    with pytest.raises(ValidationError) as err:
        Manifest.model_validate(deps)
    assert fragment in str(err.value)


def test_definite_required_field_is_still_reported_next_to_an_unreadable_part():
    new = doc({"/orders": {"post": op(request=obj({"customer_id": STRING, "currency": STRING,
                                                     "meta": {"$ref": "#/components/schemas/Meta"}},
                                                    ["customer_id", "currency"]))}})
    changes, workflows, _ = run(ORDERS_OLD, new, manifest(order_step(["customer_id"])))
    request = {(c.subject, c.outcome) for c in checks_of(workflows) if c.kind == "request"}
    assert request == {("currency", Outcome.IMPACTED), ("request body", Outcome.NEEDS_REVIEW)}
    assert [r.step_id for r in changes[0].affected_steps] == ["s1"]
    assert Outcome.CLEAR not in {c.outcome for c in checks_of(workflows) if c.kind == "request"}


def test_assess_does_not_mutate_its_input_changes():
    from app.compare import compare
    from app.impact import assess
    from app.openapi import read_contract
    old_c, new_c = read_contract(ORDERS_OLD, "old_contract"), read_contract(ORDERS_NEW, "new_contract")
    changes = compare(old_c, new_c)
    returned, _, _ = assess(changes, old_c, new_c, Manifest.model_validate(manifest(order_step([]))))
    assert changes[0].affected_steps == [] and len(returned[0].affected_steps) == 1
