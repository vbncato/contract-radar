"""Compare two contracts with three rules. Pure functions, no I/O.

Reading order for the whole scenario:
  1. `app.openapi.load_contract`  - read the supported OpenAPI subset
  2. `compare(old, new)`          - this file: what changed (rules A, B, C)
  3. `app.impact.assess(...)`     - which declared workflow steps are affected
  4. `app.main.compare_endpoint`  - glue + HTTP

Rules:
  A  OPERATION_REMOVED       method + path exists in old, not in new
  B  REQUEST_FIELD_REQUIRED  a JSON request field is required in its parent object in new
                             and was not before (absent or optional). If the parent is
                             itself optional, the change carries a `condition`.
  C  RESPONSE_FIELD_REMOVED  a field of an explicit status's JSON response exists in old,
                             not in new. Only the top-most removed path is reported.
                             If the whole status / media type / schema disappears, one
                             change with `needs_review=True` is reported instead.

Nothing below an opaque node (see app.openapi) is ever reported as removed or required.
"""

from __future__ import annotations

from app.models import RULE_TITLES, Change, Excerpt, Rule
from app.openapi import Contract, LookupKind, Operation, SchemaIndex, excerpt, parent_of, pointer

METHOD_ORDER = {m: i for i, m in enumerate(("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE"))}
METHOD_KEYS = {m.lower() for m in METHOD_ORDER}


def compare(old: Contract, new: Contract) -> list[Change]:
    changes: list[Change] = []
    for key, old_op in old.operations.items():
        if old_op.path in new.opaque_paths:
            continue  # cannot tell; impact reports Needs review for steps on this path
        new_op = new.operation(*key)
        if new_op is None:
            changes.append(_operation_removed(old_op, new))
            continue
        changes.extend(_newly_required_request_fields(old_op, new_op))
        changes.extend(_removed_response_fields(old_op, new_op))
    return sorted(changes, key=_sort_key)


def _sort_key(change: Change) -> tuple:
    return (change.path, METHOD_ORDER.get(change.method, 99), change.rule.value, change.status or "", change.field or "")


def _change(rule: Rule, op: Operation, message: str, old: Excerpt, new: Excerpt, **extra) -> Change:
    status, fld = extra.get("status"), extra.get("field")
    change_id = f"{rule.value}:{op.method} {op.path}:{status or ''}:{fld or ''}"
    return Change(id=change_id, rule=rule, rule_title=RULE_TITLES[rule], method=op.method,
                  path=op.path, message=message, old=old, new=new, **extra)


# ------------------------------------------------------------------ rule A ----


def _operation_removed(old_op: Operation, new: Contract) -> Change:
    summary = {k: old_op.raw[k] for k in ("operationId", "summary") if k in old_op.raw}
    summary["responses"] = sorted(str(s) for s in old_op.raw.get("responses", {}))
    remaining = new.raw.get("paths", {}).get(old_op.path)
    if isinstance(remaining, dict):
        new_excerpt = Excerpt(pointer=pointer("paths", old_op.path),
                              snippet=excerpt({"methods": sorted(k.upper() for k in remaining if k in METHOD_KEYS)}))
    else:
        new_excerpt = Excerpt(pointer=pointer("paths", old_op.path), snippet="(path not present)")
    return _change(
        Rule.OPERATION_REMOVED, old_op,
        f"{old_op.method} {old_op.path} is not present in the new contract.",
        Excerpt(pointer=old_op.pointer, snippet=excerpt(summary)), new_excerpt,
    )


# ------------------------------------------------------------------ rule B ----


def _newly_required_request_fields(old_op: Operation, new_op: Operation) -> list[Change]:
    new_index = new_op.request.index if new_op.request else None
    if new_index is None:
        return []
    old_index = old_op.request.index if old_op.request else SchemaIndex(pointer="", schema={})
    if old_op.request and old_op.request.index is None:
        return []  # old body unreadable: impact reports Needs review

    changes = []
    for path, info in new_index.fields.items():
        if not info.required:
            continue
        before = old_index.fields.get(path)
        if before is not None and before.required:
            continue
        if old_index.lookup(path).kind is LookupKind.UNKNOWN:
            continue
        parent = parent_of(path)
        condition = None if new_index.effectively_required(parent) else parent
        was = "optional" if before is not None else "absent"
        message = f"'{path}' is now required in the request body (was {was})."
        if condition:
            message = f"'{path}' is now required whenever '{condition}' is sent (was {was})."
        old_ptr, old_schema = _nearest_node(old_index, parent) if old_op.request else (old_op.pointer, None)
        new_ptr, new_schema = new_index.node(parent)
        changes.append(_change(
            Rule.REQUEST_FIELD_REQUIRED, new_op, message,
            Excerpt(pointer=old_ptr, snippet=excerpt(old_schema) if old_schema is not None else "(no JSON request body)"),
            Excerpt(pointer=new_ptr, snippet=excerpt(new_schema)),
            field=path, condition=condition,
        ))
    return changes


def _nearest_node(index: SchemaIndex, path: str) -> tuple[str, object]:
    while path and path not in index.fields:
        path = parent_of(path)
    return index.node(path)


# ------------------------------------------------------------------ rule C ----


def _removed_response_fields(old_op: Operation, new_op: Operation) -> list[Change]:
    changes = []
    for status, old_body in old_op.responses.items():
        old_index = old_body.index
        if old_index is None:
            continue  # unreadable before: nothing can be said to be removed
        new_body = new_op.response(status)
        if new_body.index is None:
            changes.append(_change(
                Rule.RESPONSE_FIELD_REMOVED, new_op,
                f"Response {status} can no longer be read as JSON: {new_body.problem}.",
                Excerpt(pointer=old_index.pointer, snippet=excerpt(old_index.schema)),
                Excerpt(pointer=f"{new_op.pointer}/responses", snippet=excerpt(new_op.raw.get("responses", {}), depth=2)),
                status=status, needs_review=True,
            ))
            continue
        new_index = new_body.index
        for path in old_index.fields:
            found = new_index.lookup(path)
            if found.kind is not LookupKind.MISSING or found.missing_from != path:
                continue  # present, unknown, or covered by a removed ancestor
            parent = parent_of(path)
            old_ptr, old_schema = old_index.node(parent)
            new_ptr, new_schema = _nearest_node(new_index, parent)
            changes.append(_change(
                Rule.RESPONSE_FIELD_REMOVED, new_op,
                f"'{path}' is no longer in the {status} response.",
                Excerpt(pointer=old_ptr, snippet=excerpt(old_schema)),
                Excerpt(pointer=new_ptr, snippet=excerpt(new_schema)),
                status=status, field=path,
            ))
    return changes
