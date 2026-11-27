# Contract Radar

**See which workflows an API change affects.**

Contract Radar compares two versions of an OpenAPI contract and checks them against an explicit
list of workflow dependencies. Before the release, it tells you which declared automation steps
break, why, at which step, and what to change.

![Contract Radar showing two impacted workflows and a before/after diff](docs/screenshots/comparison.png)

## Problem

An engineer is about to ship a new API version. Integrations such as export jobs, order intake and
tracking pollers depend on specific operations and fields. A generic OpenAPI diff lists every
change but does not say *which automation breaks*. Contract Radar works from a small manifest
in which each workflow step declares the operation it calls, the fields it sends and the fields
it reads. It reports:

1. what changed between the two contracts (three rules, below);
2. which declared workflows are affected, at which step, and why;
3. which declared dependencies were checked and show no impact;
4. what it could not check, and why (**Needs review**).

It checks **declared dependencies** on a **supported subset of OpenAPI**. It is not a full
compatibility checker, and it says nothing about integrations that are not in the manifest.

## Quick Start

Requires Python 3.11+ (verified on 3.14 locally and 3.13 in the Docker image).

```bash
cd contract-radar
python -m venv .venv
# Windows: .venv\Scripts\activate      macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
uvicorn app.main:app --port 8000
```

Open <http://127.0.0.1:8000>, press **Load example**, then **Compare versions**.
(If port 8000 is taken, use another one, e.g. `--port 8799`.)

Or with Docker:

```bash
docker build -t contract-radar .
docker run --rm -p 8000:8000 contract-radar
```

Run the tests:

```bash
python -m pytest -q
```

## Example

The built-in **Store API upgrade** (`examples/store-api-upgrade/`) moves a store API from 1.4 to 2.0:

| Workflow | Declared dependency | Change in 2.0 | Result |
|---|---|---|---|
| Invoice Export | reads `invoice.total` from `GET /invoices/{id}` → 200 | `invoice.total` removed (replaced by `amount_due`) | **Impacted** (rule C) |
| Order Intake | sends `customer_id`, `items` to `POST /orders` | `currency` is now required | **Impacted** (rule B) |
| Shipment Tracking | reads `tracking.status`, `tracking.carrier` | only an optional `tracking.eta` was added | **No impact detected for declared dependencies** |

Expected summary: **2 impacted, 1 with no impact detected, 0 needing review**, 4 contract changes.
Two changes have no declared dependency and stay visible in the change list only:
`invoice.legacy_ref` removed, and `shipping.country` now required whenever `shipping` is sent.

Try the fix: in the dependency manifest, change Order Intake to
`"sends_request_fields": ["customer_id", "items", "currency"]` and compare again. Order Intake
becomes "No impact detected"; Invoice Export stays impacted.

Two more scenarios are in the example selector:

- `removed-operation/`: `GET /customers/{id}/orders` is removed; the CRM Sync step that calls it is
  impacted, the step calling `GET /customers/{id}` is not. `DELETE /orders/{id}` is also removed
  but has no declared dependency.
- `needs-review/`: the new contract uses `$ref` and `allOf`. Invoice Export and Order Intake are
  reported as **Needs review**, Shipment Tracking is still checked and clear.

### Dependency manifest

```json
{
  "workflows": [
    {
      "id": "invoice-export",
      "name": "Invoice Export",
      "steps": [
        {
          "id": "fetch-invoice",
          "name": "Fetch invoice",
          "method": "GET",
          "path": "/invoices/{id}",
          "response_status": "200",
          "reads_response_fields": ["invoice.total"],
          "sends_request_fields": []
        }
      ]
    }
  ]
}
```

- `method` + `path` identify the operation, matched exactly against the contract (`operationId` is not used).
- `reads_response_fields` are dot-separated object paths in the JSON response of `response_status`
  (an explicit code such as `"200"`; required when fields are read).
- `sends_request_fields` are the fields the step declares it sends in the JSON request body.
  Declaring `customer.id` counts as sending `customer` too.
- Contract Radar analyses this manifest only. It does not infer dependencies from code,
  expressions or n8n exports.

**Manifest rules.** Structural problems are rejected as an input error, with the location shown
next to the dependencies field: invalid JSON, unknown keys, duplicate workflow IDs, duplicate step
IDs within a workflow, unknown HTTP methods, wildcard status codes, array field paths such as
`items[0].id`, and `reads_response_fields` without `response_status`. Dependencies that do not
match the **old** contract (unknown operation, undeclared status, field not present) are reported
as **Needs review** for that step only, so the rest of the manifest is still analysed. A sent
field that exists in neither contract is also Needs review. Repeated field entries are
de-duplicated.

### API

`POST /api/compare` with three JSON documents as strings:

```json
{ "old_contract": "{...}", "new_contract": "{...}", "dependencies": "{...}" }
```

It returns `summary`, `changes` (rule, method, path, status, field, message, old/new excerpts with
JSON pointers, affected steps) and `workflows` (each step with one check per declared dependency:
`impacted`, `needs_review` or `clear`, with reason and action). Input problems return `422` with
`{"errors": [{"input": "new_contract", "message": "...", "location": "line 3, column 13"}]}`.

## Architecture

Four small parts; the HTTP handler only glues them together. Start reading at `compare()`.

```
app/openapi.py   read + validate the supported OpenAPI subset -> Contract, SchemaIndex
app/compare.py   compare(old, new) -> [Change]            pure, rules A/B/C
app/impact.py    assess(changes, old, new, manifest)      pure, per-step checks + summary
app/main.py      FastAPI: POST /api/compare, examples, static page
app/models.py    Pydantic: manifest input, result output
app/web/         one page: index.html, app.js, styles.css (no build step)
```

Every analysis runs in memory within one request. No database, no auth, no network access: URLs
in `$ref` are never fetched. More detail in [docs/architecture.md](docs/architecture.md).

## Scope

### Rules covered

| Rule | Detects | Step is impacted when | Suggested action |
|---|---|---|---|
| **A** Operation removed | method + path in old contract, not in new | the step calls that operation | move the call to another operation |
| **B** Request field became required | a JSON request field is required in its parent in new, and was absent or optional in old | the step does not declare sending it (see nesting below) | update the payload |
| **C** Response field removed | a field of an explicit status's JSON response exists in old, not in new | the step reads that field, or a child of a removed parent | replace the read field |

- **Nesting (rule B):** a field that becomes required inside an *optional* object is required only
  when that object is sent. Such a change carries a condition ("whenever `shipping` is sent") and
  impacts a step only if the step sends something under `shipping` without the new field.
- **Response codes (rule C):** each status is compared on its own; a step reading 200 is not
  affected by a change in 404.
- **Whole response gone:** if the step's status, its `application/json` media type or its schema
  disappears, the step gets one **Needs review** item, not one removal per field.
- An added optional field never marks a workflow as impacted.
- Output order is stable: workflows sort as impacted → needs review → clear, then by manifest
  order; changes sort by path, method, rule, status and field. The same input gives byte-identical
  output.
- A workflow counts once in the summary (impacted beats needs review), so the three counts add up
  to the number of declared workflows.

### Supported input

- JSON OpenAPI **3.0.x and 3.1.x**, up to **512 KiB per document** (UTF-8 bytes).
- `paths` and the operations `get, put, post, delete, options, head, patch, trace`.
- `requestBody` with `application/json`; responses with an **explicit** status code and `application/json`.
- Inline object schemas: `properties` and `required`, nested to any object depth (up to 32 levels).
  `type` may be a 3.1 type array such as `["object", "null"]`.

### Not supported (by design in this version)

- YAML, Swagger 2.0, schemas fetched by URL.
- `$ref` (internal or external) and `oneOf` / `anyOf` / `allOf` / `not`. These are **never** treated
  as empty objects. A dependency that touches one is reported as **Needs review** with the JSON
  pointer. For request bodies the rule is conservative: any such node in either version adds a
  Needs review item to every step calling the operation, while definite rule B findings elsewhere
  in the same body are still reported.
- Fields inside arrays: paths cannot go into arrays, and fields that become required inside array
  items are not detected.
- Array segments in field paths, wildcard responses (`2XX`, `default`; a step whose status is only
  covered by one is Needs review), media types other than `application/json`.
- Property names that contain `.` (in `properties` or listed only in `required`) cannot be addressed
  by field paths. The rules skip them, and a dependency that touches one is **Needs review**.
- Path parameters are matched literally: `/invoices/{id}` and `/invoices/{invoiceId}` are different
  operations, so a rename shows as a removal.
- Other kinds of breaking change (type changes, enum narrowing, parameters, headers, auth,
  security schemes) are not checked.
