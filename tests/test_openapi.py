import json

import pytest

from app.openapi import MAX_DOCUMENT_BYTES, InputError, LookupKind, index_schema, load_contract, read_contract
from tests.conftest import doc, obj, op


def test_reads_operations_by_method_and_path_not_operation_id():
    contract = read_contract(doc({"/a": {"get": {**op({"200": obj({})}), "operationId": "x"},
                                         "parameters": [], "summary": "not an operation"}}), "old_contract")
    assert list(contract.operations) == [("GET", "/a")]


def test_nested_object_fields_are_indexed_with_required_flags():
    index = index_schema(obj({"invoice": obj({"total": {"type": "number"}}, ["total"])}), "#/s")
    assert index.lookup("invoice.total").kind is LookupKind.FOUND
    assert index.fields["invoice.total"].required is True
    assert index.fields["invoice"].required is False
    assert index.effectively_required("invoice.total") is False
    assert index.fields["invoice.total"].pointer == "#/s/properties/invoice/properties/total"


def test_missing_lookup_reports_top_most_missing_segment():
    index = index_schema(obj({"invoice": obj({"id": {"type": "string"}})}), "#/s")
    assert index.lookup("invoice.total").missing_from == "invoice.total"
    assert index.lookup("order.id").missing_from == "order"


@pytest.mark.parametrize("schema", [
    {"$ref": "#/components/schemas/X"},
    {"oneOf": [obj({})]},
    {"anyOf": [obj({})]},
    {"allOf": [obj({})]},
    {"type": "array", "items": obj({})},
])
def test_unsupported_root_is_opaque_never_an_empty_object(schema):
    index = index_schema(schema, "#/s")
    assert "" in index.opaque
    assert index.lookup("anything").kind is LookupKind.UNKNOWN


def test_ref_below_root_makes_only_that_subtree_unknown():
    index = index_schema(obj({"a": {"$ref": "#/x"}, "b": {"type": "string"}}), "#/s")
    assert index.lookup("a").kind is LookupKind.FOUND
    assert index.lookup("a.child").kind is LookupKind.UNKNOWN
    assert index.lookup("b").kind is LookupKind.FOUND
    assert index.lookup("c").kind is LookupKind.MISSING


def test_openapi_3_0_and_3_1_are_accepted():
    for version in ("3.0.3", "3.1.0"):
        assert read_contract(doc({}, version), "old_contract").version == version


@pytest.mark.parametrize("document,fragment", [
    ({"swagger": "2.0", "paths": {}}, "Swagger 2.0"),
    ({"openapi": "4.0.0", "paths": {}}, "Unsupported OpenAPI version"),
    ({"openapi": "3.1.0"}, "no 'paths'"),
    ([1, 2], "must be a JSON object"),
])
def test_unsupported_documents_raise_input_error(document, fragment):
    with pytest.raises(InputError) as err:
        read_contract(document, "new_contract")
    assert fragment in err.value.message
    assert err.value.input_name == "new_contract"


def test_invalid_json_reports_line_and_column():
    with pytest.raises(InputError) as err:
        load_contract('{\n  "openapi": "3.1.0",\n  "paths": {,}\n}', "old_contract")
    assert err.value.message.startswith("Invalid JSON")
    assert err.value.location == "line 3, column 13"


def test_document_size_limit_is_measured_in_utf8_bytes():
    padding = "é" * (MAX_DOCUMENT_BYTES // 2 + 1)  # 2 bytes each in UTF-8
    with pytest.raises(InputError) as err:
        load_contract(json.dumps({"openapi": "3.1.0", "paths": {}, "x": padding}, ensure_ascii=False), "old_contract")
    assert "limit is" in err.value.message


def test_wildcard_statuses_are_not_treated_as_explicit_codes():
    contract = read_contract(doc({"/a": {"get": op({"2XX": obj({}), "default": obj({})})}}), "old_contract")
    body = contract.operation("GET", "/a").response("200")
    assert body.index is None and "only covered by '2XX'" in body.problem


def test_non_json_media_type_is_a_problem_not_an_empty_schema():
    raw = doc({"/a": {"get": {"responses": {"200": {"content": {"text/csv": {"schema": {"type": "string"}}}}}}}})
    body = read_contract(raw, "old_contract").operation("GET", "/a").response("200")
    assert body.index is None and "application/json" in body.problem


def test_openapi_3_1_type_arrays_are_read_as_objects():
    index = index_schema({"type": ["object", "null"], "properties": {"a": {"type": ["object", "null"],
                          "properties": {"b": {"type": "string"}}}}}, "#/s")
    assert index.lookup("a.b").kind is LookupKind.FOUND


def test_specification_extensions_under_paths_are_ignored():
    contract = read_contract(doc({"x-internal": {"owner": "billing"}, "/a": {"get": op()}}), "old_contract")
    assert list(contract.operations) == [("GET", "/a")]


def test_dotted_names_are_opaque_in_properties_and_in_required_only():
    string = {"type": "string"}
    index = index_schema({"type": "object", "properties": {"x.y": string, "ok": string},
                          "required": ["x.y", "a.b", "ok"]}, "#/s")
    assert set(index.fields) == {"ok"}
    assert set(index.opaque) == {"x.y", "a.b"}
    assert all("'.'" in o.reason for o in index.opaque.values())
