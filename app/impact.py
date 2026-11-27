"""Map contract changes onto declared workflow dependencies. Pure function, no I/O.

Each step produces a list of checks, one per declared dependency:
  operation       the step's method + path
  request         newly required fields vs. `sends_request_fields`
  response_field  each entry of `reads_response_fields` at `response_status`

Manifest rule (documented in README): structural manifest errors (duplicate IDs,
bad method, malformed field path) are rejected as input errors before analysis.
Dependencies that do not match the *old* contract (unknown operation, undeclared
status, field not present) become "Needs review" for that step only, so the rest
of the manifest is still analysed.
"""

from __future__ import annotations

from app.models import (
    Change, Check, Manifest, Outcome, Rule, Step, StepRef, StepResult, Summary, WorkflowResult,
)
from app.openapi import Contract, LookupKind, Operation, prefixes

SEVERITY = {Outcome.IMPACTED: 0, Outcome.NEEDS_REVIEW: 1, Outcome.CLEAR: 2}


def assess(changes: list[Change], old: Contract, new: Contract, manifest: Manifest
           ) -> tuple[list[Change], list[WorkflowResult], Summary]:
    """Return changes with `affected_steps` filled, workflow results
    (impacted first, then needs review, then clear) and a summary. Inputs are not modified.
    """
    by_id = {c.id: c.model_copy(update={"affected_steps": []}) for c in changes}
    results = []
    for workflow in manifest.workflows:
        steps = []
        for step in workflow.steps:
            checks = _check_step(step, old, new, by_id)
            for check in checks:
                if check.change_id and check.outcome is not Outcome.CLEAR:
                    ref = StepRef(workflow_id=workflow.id, step_id=step.id)
                    if ref not in by_id[check.change_id].affected_steps:
                        by_id[check.change_id].affected_steps.append(ref)
            steps.append(StepResult(
                id=step.id, name=step.name, method=step.method, path=step.path,
                response_status=step.response_status, outcome=_worst(c.outcome for c in checks), checks=checks,
            ))
        results.append(WorkflowResult(id=workflow.id, name=workflow.name,
                                      outcome=_worst(s.outcome for s in steps), steps=steps))

    order = {w.id: i for i, w in enumerate(manifest.workflows)}
    results.sort(key=lambda w: (SEVERITY[w.outcome], order[w.id]))
    count = {o: sum(1 for w in results if w.outcome is o) for o in Outcome}
    summary = Summary(workflows=len(results), impacted=count[Outcome.IMPACTED],
                      no_impact=count[Outcome.CLEAR], needs_review=count[Outcome.NEEDS_REVIEW],
                      changes=len(changes))
    return list(by_id.values()), results, summary


def _worst(outcomes) -> Outcome:
    return min(outcomes, key=lambda o: SEVERITY[o], default=Outcome.CLEAR)


def _review(kind: str, subject: str, reason: str, pointer: str | None = None, change_id: str | None = None) -> Check:
    return Check(kind=kind, subject=subject, outcome=Outcome.NEEDS_REVIEW, reason=reason,
                 action="Check this dependency by hand against the new contract.", pointer=pointer,
                 change_id=change_id)


def _check_step(step: Step, old: Contract, new: Contract, changes: dict[str, Change]) -> list[Check]:
    subject = f"{step.method} {step.path}"
    for contract, label in ((old, "old"), (new, "new")):
        if step.path in contract.opaque_paths:
            return [_review("operation", subject, f"In the {label} contract, {contract.opaque_paths[step.path]}.")]

    old_op = old.operation(step.method, step.path)
    if old_op is None:
        return [_review("operation", subject,
                        "This operation is not in the old contract. The manifest may be stale or misspelled "
                        "(operations are matched by exact method + path).")]
    new_op = new.operation(step.method, step.path)
    if new_op is None:
        change_id = f"A:{subject}::"
        return [Check(kind="operation", subject=subject, outcome=Outcome.IMPACTED, change_id=change_id,
                      reason=f"{subject} was removed in the new contract.",
                      action="Move this step to a replacement operation, or retire the step before the release.")]

    checks = [Check(kind="operation", subject=subject, outcome=Outcome.CLEAR,
                    reason="Operation is present in both contracts.")]
    checks += _check_request(step, old_op, new_op, changes)
    checks += _check_response(step, old_op, new_op, changes)
    return checks


# ---------------------------------------------------------------- request ----


def _sends(step: Step, path: str) -> bool:
    """A field counts as sent if it, or any field below it, is declared."""
    return any(f == path or f.startswith(path + ".") for f in step.sends_request_fields)


def _check_request(step: Step, old_op: Operation, new_op: Operation, changes: dict[str, Change]) -> list[Check]:
    if old_op.request is None and new_op.request is None and not step.sends_request_fields:
        return []  # no body on either side and nothing declared: nothing to check
    subject = "request body"
    checks: list[Check] = []

    # Parts of either request schema that cannot be read: conservative Needs review.
    for op, label in ((old_op, "old"), (new_op, "new")):
        body = op.request
        if body is None:
            continue
        if body.index is None:
            checks.append(_review("request", subject, f"The {label} request body {body.problem}.", f"{op.pointer}/requestBody"))
        elif body.index.opaque:
            spot = next(iter(body.index.opaque.values()))
            where = f"'{spot.path}'" if spot.path else "the schema root"
            checks.append(_review("request", subject,
                                  f"The {label} request schema at {where} {spot.reason}; "
                                  "other required fields cannot be fully verified.", spot.pointer))
    if new_op.request is None and step.sends_request_fields:
        checks.append(_review("request", subject, "The new contract declares no JSON request body, "
                              "but this step declares fields it sends.", new_op.pointer))

    known = [op.request.index for op in (old_op, new_op) if op.request and op.request.index]
    for sent in step.sends_request_fields:
        if known and not any(index.lookup(sent).kind is not LookupKind.MISSING for index in known):
            checks.append(_review("request", sent, f"Declared sent field '{sent}' is not in the old or new request schema."))

    # Definite rule B findings are reported even when another part of the schema needs review.
    prefix = f"B:{new_op.method} {new_op.path}::"
    for change_id, change in changes.items():
        if not change_id.startswith(prefix) or change.field is None:
            continue
        applies = change.condition is None or _sends(step, change.condition)
        if applies and not _sends(step, change.field):
            when = f" whenever it sends '{change.condition}'" if change.condition else ""
            checks.append(Check(
                kind="request", subject=change.field, outcome=Outcome.IMPACTED, change_id=change_id,
                reason=f"The new contract requires '{change.field}'{when}, and this step does not declare sending it.",
                action=f"Update the payload: add '{change.field}' to the request this step sends"
                       f"{(' with ' + repr(change.condition)) if change.condition else ''}.",
            ))
    if not checks:
        reason = ("No newly required request field is missing from the declared payload."
                  if new_op.request else "The new contract requires no JSON request body.")
        checks.append(Check(kind="request", subject=subject, outcome=Outcome.CLEAR, reason=reason))
    return checks


# --------------------------------------------------------------- response ----


def _check_response(step: Step, old_op: Operation, new_op: Operation, changes: dict[str, Change]) -> list[Check]:
    if not step.reads_response_fields:
        return []
    status = step.response_status
    assert status is not None  # guaranteed by the manifest model
    subject = f"response {status}"

    old_body = old_op.response(status)
    if old_body.index is None:
        return [_review("response_field", subject, f"In the old contract, response {old_body.problem}.", old_op.pointer)]
    new_body = new_op.response(status)
    if new_body.index is None:
        change_id = f"C:{new_op.method} {new_op.path}:{status}:"
        return [_review("response_field", subject,
                        f"In the new contract, response {new_body.problem}. Field removals cannot be classified.",
                        f"{new_op.pointer}/responses", change_id=change_id if change_id in changes else None)]

    checks = []
    for read in step.reads_response_fields:
        before = old_body.index.lookup(read)
        if before.kind is LookupKind.UNKNOWN:
            checks.append(_review("response_field", read,
                                  f"Old {status} schema {_where(before.opaque.path)} {before.opaque.reason}.",
                                  before.opaque.pointer))
            continue
        if before.kind is LookupKind.MISSING:
            checks.append(_review("response_field", read,
                                  f"'{read}' is not in the old {status} response; the manifest may be stale.",
                                  old_body.index.pointer))
            continue
        after = new_body.index.lookup(read)
        if after.kind is LookupKind.FOUND:
            checks.append(Check(kind="response_field", subject=read, outcome=Outcome.CLEAR,
                                reason=f"'{read}' is present in both {status} responses."))
        elif after.kind is LookupKind.UNKNOWN:
            checks.append(_review("response_field", read,
                                  f"New {status} schema {_where(after.opaque.path)} {after.opaque.reason}.",
                                  after.opaque.pointer))
        else:
            removed = after.missing_from
            assert removed is not None and removed in prefixes(read)
            note = "" if removed == read else f" (its parent '{removed}' was removed)"
            checks.append(Check(
                kind="response_field", subject=read, outcome=Outcome.IMPACTED,
                change_id=f"C:{new_op.method} {new_op.path}:{status}:{removed}",
                reason=f"This step reads '{read}' from the {status} response; it is gone in the new contract{note}.",
                action=f"Replace the read of '{read}' with a field that exists in the new {status} response.",
            ))
    return checks


def _where(path: str) -> str:
    return f"at '{path}'" if path else "at the root"
