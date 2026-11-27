from app.compare import compare
from app.models import Rule
from app.openapi import read_contract
from tests.conftest import doc, obj, op

STRING = {"type": "string"}


def diff(old_paths: dict, new_paths: dict):
    return compare(read_contract(doc(old_paths), "old_contract"), read_contract(doc(new_paths), "new_contract"))


def test_identical_contracts_have_no_changes():
    paths = {"/a": {"get": op({"200": obj({"x": STRING})}, request=obj({"y": STRING}, ["y"]))}}
    assert diff(paths, paths) == []


def test_removed_operation_is_reported_with_method_and_path():
    changes = diff({"/a": {"get": op(), "delete": op()}}, {"/a": {"get": op()}})
    assert [(c.rule, c.method, c.path) for c in changes] == [(Rule.OPERATION_REMOVED, "DELETE", "/a")]
    assert "GET" in changes[0].new.snippet  # remaining methods on the path are shown


def test_added_optional_fields_are_not_changes():
    old = {"/a": {"post": op({"200": obj({"x": STRING})}, request=obj({"y": STRING}))}}
    new = {"/a": {"post": op({"200": obj({"x": STRING, "z": STRING})}, request=obj({"y": STRING, "w": STRING}))}}
    assert diff(old, new) == []


def test_new_required_field_and_optional_becoming_required():
    old = {"/a": {"post": op(request=obj({"y": STRING}))}}
    new = {"/a": {"post": op(request=obj({"y": STRING, "currency": STRING}, ["y", "currency"]))}}
    changes = diff(old, new)
    assert [(c.rule, c.field, c.condition) for c in changes] == [
        (Rule.REQUEST_FIELD_REQUIRED, "currency", None), (Rule.REQUEST_FIELD_REQUIRED, "y", None)]
    assert "was absent" in changes[0].message and "was optional" in changes[1].message


def test_required_inside_optional_parent_is_conditional():
    old = {"/a": {"post": op(request=obj({"shipping": obj({"country": STRING})}))}}
    new = {"/a": {"post": op(request=obj({"shipping": obj({"country": STRING}, ["country"])}))}}
    [change] = diff(old, new)
    assert change.field == "shipping.country" and change.condition == "shipping"


def test_required_inside_required_parent_is_unconditional():
    old = {"/a": {"post": op(request=obj({"customer": obj({"id": STRING})}, ["customer"]))}}
    new = {"/a": {"post": op(request=obj({"customer": obj({"id": STRING}, ["id"])}, ["customer"]))}}
    [change] = diff(old, new)
    assert change.field == "customer.id" and change.condition is None


def test_removed_nested_field_and_removed_parent_report_top_most_path():
    old = {"/a": {"get": op({"200": obj({"invoice": obj({"total": STRING, "id": STRING}), "meta": obj({"page": STRING})})})}}
    new = {"/a": {"get": op({"200": obj({"invoice": obj({"id": STRING})})})}}
    assert [c.field for c in diff(old, new)] == ["invoice.total", "meta"]  # not meta.page as well


def test_response_codes_are_compared_separately():
    old = {"/a": {"get": op({"200": obj({"x": STRING}), "404": obj({"error": STRING})})}}
    new = {"/a": {"get": op({"200": obj({"x": STRING}), "404": obj({"message": STRING})})}}
    [change] = diff(old, new)
    assert (change.status, change.field) == ("404", "error")


def test_ref_in_new_schema_is_not_reported_as_removal():
    old = {"/a": {"get": op({"200": obj({"invoice": obj({"total": STRING})})})}}
    new = {"/a": {"get": op({"200": obj({"invoice": {"$ref": "#/components/schemas/Invoice"}})})}}
    assert diff(old, new) == []


def test_vanished_response_is_one_needs_review_change_not_per_field():
    old = {"/a": {"get": op({"200": obj({"a": STRING, "b": STRING, "c": STRING})})}}
    new = {"/a": {"get": op({"201": obj({"a": STRING})})}}
    [change] = diff(old, new)
    assert change.needs_review and change.field is None and change.status == "200"


def test_order_is_stable_and_independent_of_document_order():
    removed = {"/b": {"get": op()}, "/a": {"post": op(), "get": op()}}
    first = diff(removed, {})
    reordered = diff({"/a": {"get": op(), "post": op()}, "/b": {"get": op()}}, {})
    assert [c.id for c in first] == [c.id for c in reordered] == ["A:GET /a::", "A:POST /a::", "A:GET /b::"]


def test_property_names_with_dots_are_not_misread_as_nested_paths():
    from app.models import Outcome
    from tests.conftest import checks_of, manifest, run, step
    old = doc({"/a": {"get": op({"200": obj({"a.b": STRING, "c": STRING})})}})
    new = doc({"/a": {"get": op({"200": obj({"c": STRING})})}})
    changes, workflows, _ = run(old, new, manifest(step(path="/a", reads_response_fields=["a.b"])))
    assert changes == []  # never reported as a bogus removal of "a"
    [check] = [c for c in checks_of(workflows) if c.kind == "response_field"]
    assert check.outcome is Outcome.NEEDS_REVIEW and "'.'" in check.reason
