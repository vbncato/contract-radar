import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.openapi import MAX_DOCUMENT_BYTES
from tests.conftest import example_texts

client = TestClient(app)


def post(payload: dict):
    return client.post("/api/compare", json=payload)


def test_store_demo_through_the_real_endpoint(store_example):
    response = post(store_example)
    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {"workflows": 3, "impacted": 2, "no_impact": 1, "needs_review": 0, "changes": 4}
    status = {w["name"]: w["outcome"] for w in body["workflows"]}
    assert status == {"Invoice Export": "impacted", "Order Intake": "impacted", "Shipment Tracking": "clear"}

    findings = {c["subject"]: c for w in body["workflows"] for s in w["steps"] for c in s["checks"]
                if c["outcome"] == "impacted"}
    assert set(findings) == {"invoice.total", "currency"}
    by_id = {c["id"]: c for c in body["changes"]}
    total = by_id[findings["invoice.total"]["change_id"]]
    assert (total["rule"], total["method"], total["path"], total["status"]) == ("C", "GET", "/invoices/{id}", "200")
    assert '"total"' in total["old"]["snippet"] and '"total"' not in total["new"]["snippet"]
    assert total["old"]["pointer"].startswith("#/paths/~1invoices~1{id}/get/responses/200")
    currency = by_id[findings["currency"]["change_id"]]
    assert currency["rule"] == "B" and '"currency"' in currency["new"]["snippet"]


def test_store_demo_after_declaring_currency_clears_order_intake(store_example):
    deps = json.loads(store_example["dependencies"])
    order_step = deps["workflows"][1]["steps"][0]
    order_step["sends_request_fields"].append("currency")
    body = post({**store_example, "dependencies": json.dumps(deps)}).json()
    status = {w["name"]: w["outcome"] for w in body["workflows"]}
    assert status == {"Invoice Export": "impacted", "Order Intake": "clear", "Shipment Tracking": "clear"}
    assert body["summary"]["impacted"] == 1 and body["summary"]["no_impact"] == 2


def test_removed_operation_example():
    body = post(example_texts("removed-operation")).json()
    [removed] = [c for c in body["changes"] if c["path"] == "/customers/{id}/orders"]
    assert removed["rule"] == "A" and removed["affected_steps"] == [
        {"workflow_id": "crm-sync", "step_id": "list-customer-orders"}]
    assert any(c["method"] == "DELETE" and not c["affected_steps"] for c in body["changes"])


def test_needs_review_example_mixes_checked_and_unchecked_dependencies():
    body = post(example_texts("needs-review")).json()
    assert body["summary"] == {"workflows": 3, "impacted": 0, "no_impact": 1, "needs_review": 2, "changes": 0}
    status = {w["name"]: w["outcome"] for w in body["workflows"]}
    assert status == {"Invoice Export": "needs_review", "Order Intake": "needs_review", "Shipment Tracking": "clear"}


def test_same_input_gives_byte_identical_output(store_example):
    assert post(store_example).content == post(store_example).content


def test_invalid_json_is_attached_to_the_right_input(store_example):
    response = post({**store_example, "new_contract": '{"openapi": "3.1.0", "paths": '})
    assert response.status_code == 422
    [error] = response.json()["errors"]
    assert error["input"] == "new_contract" and error["message"].startswith("Invalid JSON")
    assert error["location"].startswith("line 1")


def test_all_broken_inputs_are_reported_at_once():
    response = post({"old_contract": "", "new_contract": '{"swagger": "2.0"}', "dependencies": '{"workflows": 1}'})
    assert [e["input"] for e in response.json()["errors"]] == ["old_contract", "new_contract", "dependencies"]


def test_document_over_the_limit_is_rejected(store_example):
    big = json.dumps({"openapi": "3.1.0", "paths": {}, "pad": "x" * MAX_DOCUMENT_BYTES})
    response = post({**store_example, "old_contract": big})
    assert response.status_code == 422
    assert response.json()["errors"][0]["input"] == "old_contract"
    assert "limit is 524,288 bytes" in response.json()["errors"][0]["message"]


def test_oversized_request_is_rejected_before_parsing():
    response = client.post("/api/compare", content=b"{}", headers={"content-length": str(10 * 1024 * 1024),
                                                                    "content-type": "application/json"})
    assert response.status_code == 413


def test_manifest_error_names_the_location(store_example):
    deps = json.loads(store_example["dependencies"])
    deps["workflows"][1]["id"] = "invoice-export"
    [error] = post({**store_example, "dependencies": json.dumps(deps)}).json()["errors"]
    assert error["input"] == "dependencies" and "duplicate workflow id 'invoice-export'" in error["message"]


def test_missing_input_field_is_reported(store_example):
    payload = dict(store_example)
    del payload["dependencies"]
    [error] = post(payload).json()["errors"]
    assert error["input"] == "dependencies"


def test_user_text_is_returned_verbatim_not_interpreted(store_example):
    deps = json.loads(store_example["dependencies"])
    deps["workflows"][0]["name"] = '<img src=x onerror="alert(1)">'
    body = post({**store_example, "dependencies": json.dumps(deps)}).json()
    assert '<img src=x onerror="alert(1)">' in [w["name"] for w in body["workflows"]]


@pytest.mark.parametrize("name", ["store-api-upgrade", "removed-operation", "needs-review"])
def test_examples_endpoint_and_page(name):
    assert set(client.get(f"/api/examples/{name}").json()) == {"old_contract", "new_contract", "dependencies"}


def test_unknown_example_and_traversal_are_404():
    assert client.get("/api/examples/nope").status_code == 404
    assert client.get("/api/examples/..%2Fapp").status_code == 404


def test_page_and_health():
    page = client.get("/")
    assert page.status_code == 200 and "Contract Radar" in page.text
    assert client.get("/healthz").json() == {"status": "ok"}


def test_dotted_required_only_name_is_needs_review_not_a_server_error():
    from tests.conftest import doc, obj, op
    string = {"type": "string"}
    old = doc({"/a": {"post": op(request=obj({"x": string}))},
               "/b": {"get": op({"200": obj({"gone": string, "kept": string})})}})
    new = doc({"/a": {"post": op(request={**obj({"x": string}), "required": ["a.b"]})},
               "/b": {"get": op({"200": obj({"kept": string})})}})
    deps = {"workflows": [
        {"id": "dotted", "name": "Dotted", "steps": [
            {"id": "s1", "name": "Send", "method": "POST", "path": "/a", "sends_request_fields": ["x"]}]},
        {"id": "reader", "name": "Reader", "steps": [
            {"id": "s1", "name": "Read", "method": "GET", "path": "/b",
             "response_status": "200", "reads_response_fields": ["gone"]}]},
    ]}
    response = post({"old_contract": json.dumps(old), "new_contract": json.dumps(new),
                     "dependencies": json.dumps(deps)})
    assert response.status_code == 200
    body = response.json()
    assert {w["name"]: w["outcome"] for w in body["workflows"]} == {"Dotted": "needs_review", "Reader": "impacted"}
    [dotted] = [w for w in body["workflows"] if w["name"] == "Dotted"]
    reasons = [c["reason"] for s in dotted["steps"] for c in s["checks"] if c["outcome"] == "needs_review"]
    assert any("'.'" in r for r in reasons)
    assert body["summary"]["impacted"] == 1 and body["summary"]["needs_review"] == 1
