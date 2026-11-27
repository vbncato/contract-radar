"""Read the supported subset of an OpenAPI 3.0 / 3.1 JSON document.

What is read:
  * operations under `paths`, keyed by (HTTP method, path) — never operationId;
  * `requestBody.content["application/json"].schema`;
  * `responses[<explicit code>].content["application/json"].schema`;
  * `properties` and `required` of inline object schemas, recursively.

Anything the reader cannot interpret (`$ref`, `oneOf`/`anyOf`/`allOf`/`not`,
non-object roots, excessive nesting) is recorded as an *opaque* node with a
reason. Opaque nodes are never treated as empty objects: a lookup below one
returns UNKNOWN, which the impact step reports as "Needs review".
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

MAX_DOCUMENT_BYTES = 512 * 1024  # per input document, measured in UTF-8 bytes
MAX_SCHEMA_DEPTH = 32
JSON_MEDIA_TYPE = "application/json"
OPERATION_KEYS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
UNSUPPORTED_KEYWORDS = ("$ref", "oneOf", "anyOf", "allOf", "not")


class InputError(Exception):
    """A problem with one of the three inputs, attached to that input."""

    def __init__(self, input_name: str, message: str, location: str | None = None):
        super().__init__(message)
        self.input_name = input_name
        self.message = message
        self.location = location


def pointer(*parts: str) -> str:
    """Build a JSON pointer such as `#/paths/~1invoices~1{id}/get`."""
    escaped = (p.replace("~", "~0").replace("/", "~1") for p in parts)
    return "#/" + "/".join(escaped)


def parse_json(text: str, input_name: str) -> Any:
    size = len(text.encode("utf-8"))
    if size > MAX_DOCUMENT_BYTES:
        raise InputError(
            input_name,
            f"Document is {size:,} bytes; the limit is {MAX_DOCUMENT_BYTES:,} bytes "
            f"({MAX_DOCUMENT_BYTES // 1024} KiB) per document.",
        )
    if not text.strip():
        raise InputError(input_name, "Document is empty.")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(
            input_name, f"Invalid JSON: {exc.msg}.", f"line {exc.lineno}, column {exc.colno}"
        ) from None
    except RecursionError:
        raise InputError(input_name, "JSON is nested too deeply to read.") from None


# ------------------------------------------------------------ schema index ----


@dataclass(frozen=True)
class FieldInfo:
    path: str
    required: bool  # listed in the parent object's `required`
    pointer: str
    schema: Any


@dataclass(frozen=True)
class Opaque:
    path: str  # "" is the schema root
    pointer: str
    reason: str


class LookupKind(str, Enum):
    FOUND = "found"
    MISSING = "missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Lookup:
    kind: LookupKind
    missing_from: str | None = None  # shortest missing prefix, e.g. "invoice"
    opaque: Opaque | None = None


def prefixes(path: str) -> list[str]:
    """'a.b.c' -> ['a', 'a.b', 'a.b.c']"""
    parts = path.split(".")
    return [".".join(parts[: i + 1]) for i in range(len(parts))]


def parent_of(path: str) -> str:
    return path.rpartition(".")[0]


@dataclass
class SchemaIndex:
    """Flat view of one object schema: every readable field path and every opaque node."""

    pointer: str
    schema: Any
    fields: dict[str, FieldInfo] = field(default_factory=dict)
    opaque: dict[str, Opaque] = field(default_factory=dict)

    def lookup(self, path: str) -> Lookup:
        if path in self.fields:
            return Lookup(LookupKind.FOUND)
        for candidate in ["", *prefixes(path)][::-1]:
            if candidate in self.opaque:
                return Lookup(LookupKind.UNKNOWN, opaque=self.opaque[candidate])
        missing = next(p for p in prefixes(path) if p not in self.fields)
        return Lookup(LookupKind.MISSING, missing_from=missing)

    def effectively_required(self, path: str) -> bool:
        """True when the field must appear in every valid document."""
        if path == "":
            return True
        return all(p in self.fields and self.fields[p].required for p in prefixes(path))

    def node(self, path: str) -> tuple[str, Any]:
        if path == "":
            return self.pointer, self.schema
        info = self.fields[path]
        return info.pointer, info.schema


def _unsupported_reason(schema: Any) -> str | None:
    if not isinstance(schema, dict):
        return "schema is not a JSON object"
    for keyword in UNSUPPORTED_KEYWORDS:
        if keyword in schema:
            if keyword == "$ref":
                return f"uses $ref ({str(schema['$ref'])[:200]}); references are not resolved"
            return f"uses {keyword}; schema composition is not supported"
    return None


def _is_object_like(schema: dict) -> bool:
    kind = schema.get("type")
    if kind is None:
        return "properties" in schema or "required" in schema
    kinds = kind if isinstance(kind, list) else [kind]
    return "object" in kinds


def index_schema(schema: Any, ptr: str) -> SchemaIndex:
    index = SchemaIndex(pointer=ptr, schema=schema)
    reason = _unsupported_reason(schema)
    if reason is None and not _is_object_like(schema):
        kind = schema.get("type")
        reason = f"root schema type is {json.dumps(kind)}, not an object; only object fields are read"
    if reason:
        index.opaque[""] = Opaque("", ptr, reason)
        return index
    _walk(index, schema, "", ptr, depth=0)
    return index


def _walk(index: SchemaIndex, schema: dict, base: str, ptr: str, depth: int) -> None:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    if not isinstance(properties, dict) or not isinstance(required, list):
        index.opaque[base] = Opaque(base, ptr, "properties/required have an unexpected shape")
        return
    required_names = {name for name in required if isinstance(name, str)}

    for name in sorted(properties):
        child = properties[name]
        path = f"{base}.{name}" if base else name
        child_ptr = f"{ptr}/properties/{pointer(name)[2:]}"
        if "." in name:
            index.opaque[path] = _dotted_name(path, child_ptr)
            continue
        index.fields[path] = FieldInfo(path, name in required_names, child_ptr, child)
        reason = _unsupported_reason(child)
        if reason:
            index.opaque[path] = Opaque(path, child_ptr, reason)
        elif _is_object_like(child) and ("properties" in child or "required" in child):
            if depth + 1 >= MAX_SCHEMA_DEPTH:
                index.opaque[path] = Opaque(path, child_ptr, f"nested deeper than {MAX_SCHEMA_DEPTH} levels")
            else:
                _walk(index, child, path, child_ptr, depth + 1)

    # A name listed in `required` without a matching property still has to be sent.
    for name in sorted(required_names - set(properties)):
        path = f"{base}.{name}" if base else name
        if "." in name:
            index.opaque[path] = _dotted_name(path, f"{ptr}/required")
            continue
        index.fields[path] = FieldInfo(path, True, f"{ptr}/required", {})


def _dotted_name(path: str, ptr: str) -> Opaque:
    # Dot-separated field paths cannot address this name; keep it out of every rule.
    return Opaque(path, ptr, "has a '.' in its property name, which field paths cannot address")


# ---------------------------------------------------------------- contract ----


@dataclass
class Body:
    """A JSON body of an operation, or the reason it cannot be read."""

    index: SchemaIndex | None
    problem: str | None = None


@dataclass
class Operation:
    method: str
    path: str
    pointer: str
    raw: dict
    request: Body | None  # None: no requestBody declared
    responses: dict[str, Body]  # explicit status code -> body
    wildcard_statuses: list[str]

    def response(self, status: str) -> Body:
        if status in self.responses:
            return self.responses[status]
        covering = [s for s in self.wildcard_statuses if s == "default" or s.upper() == f"{status[0]}XX"]
        if covering:
            return Body(None, f"status {status} is only covered by '{covering[0]}', which is not supported")
        return Body(None, f"status {status} is not declared")


@dataclass
class Contract:
    version: str
    raw: dict
    operations: dict[tuple[str, str], Operation]
    opaque_paths: dict[str, str]  # path -> reason (path items using $ref)

    def operation(self, method: str, path: str) -> Operation | None:
        return self.operations.get((method, path))


def _read_body(container: Any, ptr: str) -> Body:
    if not isinstance(container, dict):
        return Body(None, "is not a JSON object")
    if "$ref" in container:
        return Body(None, f"uses $ref ({str(container['$ref'])[:200]}); references are not resolved")
    content = container.get("content")
    if not isinstance(content, dict) or JSON_MEDIA_TYPE not in content:
        return Body(None, f"declares no {JSON_MEDIA_TYPE} content")
    media = content[JSON_MEDIA_TYPE]
    if not isinstance(media, dict) or "schema" not in media:
        return Body(None, f"{JSON_MEDIA_TYPE} content has no schema")
    schema_ptr = f"{ptr}/content/{pointer(JSON_MEDIA_TYPE)[2:]}/schema"
    return Body(index_schema(media["schema"], schema_ptr))


def read_contract(document: Any, input_name: str) -> Contract:
    if not isinstance(document, dict):
        raise InputError(input_name, "An OpenAPI document must be a JSON object.")
    version = document.get("openapi")
    if not isinstance(version, str) or not (version.startswith("3.0.") or version.startswith("3.1.")):
        found = json.dumps(version)[:40] if version is not None else "missing"
        hint = " Swagger 2.0 documents are not supported." if "swagger" in document else ""
        raise InputError(
            input_name,
            f"Unsupported OpenAPI version ({found}). Expected an 'openapi' value of 3.0.x or 3.1.x.{hint}",
            "openapi",
        )
    paths = document.get("paths")
    if not isinstance(paths, dict):
        raise InputError(input_name, "The document has no 'paths' object.", "paths")

    operations: dict[tuple[str, str], Operation] = {}
    opaque_paths: dict[str, str] = {}
    for path, item in paths.items():
        if path.startswith("x-"):
            continue  # specification extension, not a path
        path_ptr = pointer("paths", path)
        if not path.startswith("/"):
            raise InputError(input_name, f"Path '{path[:200]}' must start with '/'.", path_ptr)
        if not isinstance(item, dict):
            raise InputError(input_name, f"Path item '{path[:200]}' must be a JSON object.", path_ptr)
        if "$ref" in item:
            opaque_paths[path] = "path item uses $ref; references are not resolved"
            continue
        for key in OPERATION_KEYS:
            if key not in item:
                continue
            op = item[key]
            op_ptr = f"{path_ptr}/{key}"
            if not isinstance(op, dict):
                raise InputError(input_name, f"Operation {key.upper()} {path[:200]} must be a JSON object.", op_ptr)
            request = None
            if "requestBody" in op:
                request = _read_body(op["requestBody"], f"{op_ptr}/requestBody")
            responses: dict[str, Body] = {}
            wildcards: list[str] = []
            raw_responses = op.get("responses", {})
            if not isinstance(raw_responses, dict):
                raise InputError(input_name, f"'responses' of {key.upper()} {path[:200]} must be an object.", op_ptr)
            for status, response in raw_responses.items():
                status = str(status)
                if len(status) == 3 and status.isdigit():
                    responses[status] = _read_body(response, f"{op_ptr}/responses/{pointer(status)[2:]}")
                else:
                    wildcards.append(status)
            operations[(key.upper(), path)] = Operation(
                key.upper(), path, op_ptr, op, request, responses, wildcards
            )
    return Contract(version, document, operations, opaque_paths)


def load_contract(text: str, input_name: str) -> Contract:
    return read_contract(parse_json(text, input_name), input_name)


# ---------------------------------------------------------------- excerpts ----


def excerpt(value: Any, depth: int = 3, max_chars: int = 1600) -> str:
    """Pretty-print a small fragment; nested containers past `depth` are elided."""

    def trim(node: Any, level: int) -> Any:
        if isinstance(node, dict):
            if level >= depth:
                return "{…}" if node else {}
            return {k: trim(v, level + 1) for k, v in node.items()}
        if isinstance(node, list):
            if level >= depth:
                return "[…]" if node else []
            return [trim(v, level + 1) for v in node]
        return node

    text = json.dumps(trim(value, 0), indent=2, ensure_ascii=False)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n…"
    return text
