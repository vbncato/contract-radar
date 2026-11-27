# Architecture

```
POST /api/compare  {old_contract, new_contract, dependencies}   (raw JSON text)
        │
        ▼
app/main.py ── parse each input separately; collect errors per input → 422
        │
        ├─ openapi.load_contract(text) ─► Contract
        │      operations[(METHOD, path)] → Operation
        │         request: Body(index | problem)
        │         responses[status]: Body(index | problem)
        │      SchemaIndex: fields{"invoice.total": FieldInfo}, opaque{"invoice": Opaque}
        │
        ├─ models.Manifest.model_validate(json)   (structural rules)
        │
        ├─ compare.compare(old, new) ─► [Change]           rules A, B, C
        │
        └─ impact.assess(changes, old, new, manifest)
               ─► [Change + affected_steps], [WorkflowResult{steps[{checks[]}]}], Summary
```

## Key idea: a flat index plus opaque nodes

`openapi.index_schema` walks an inline object schema once and flattens it into dotted paths
(`invoice`, `invoice.total`, ...) with a `required` flag per path. Whenever it meets something it
does not interpret (`$ref`, composition, a non-object root, very deep nesting), it records an
**opaque** node instead of descending. `SchemaIndex.lookup(path)` returns:

- `FOUND`: the path exists;
- `MISSING` plus the top-most missing segment: lets rule C say "parent `invoice` was removed";
- `UNKNOWN` plus the opaque node: the impact step turns this into *Needs review*.

This is what keeps an unreadable schema from turning into "field removed" or a green result.

## Rules

`compare()` is pure and only looks at the two contracts:

- **A**: keys in `old.operations` not in `new.operations`.
- **B**: request fields required-in-parent in new and not in old. If the parent is not
  effectively required (an optional ancestor), the change gets `condition = parent`.
- **C**: for each explicit status in old, old field paths whose top-most missing segment in new is
  the path itself (so only `invoice` is reported, not also `invoice.total`). A vanished status or
  media type gives one change with `needs_review = true`.

`assess()` is also pure: it returns copies of the changes with `affected_steps` filled and does
not modify its inputs. It walks the manifest. For each step it emits one check per declared dependency
(operation, request, each read field) with `impacted`, `needs_review` or `clear`, links impacted
checks to `Change.id`, and fills `Change.affected_steps`.

## Decisions

- Operation identity is `METHOD + path`, not `operationId`.
- Structural manifest errors return 422. Dependencies that do not match the old contract are
  Needs review for that step only.
- A removed operation produces only the rule A finding for that step (no B/C noise).
- Request-side Needs review is conservative: any opaque node in either version's request schema; definite rule B findings for the same step are still reported next to it.
- No interfaces or factories: one consumer per function.
