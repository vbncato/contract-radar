# Demo script (45–60 seconds)

Setup: app running at http://127.0.0.1:8000, browser at 1440×900, page freshly loaded.

| Time | On screen | Voice-over |
|---|---|---|
| 0:00–0:07 | Empty page, title and tagline | "Before shipping an API update, I want to know which automations it breaks. Contract Radar answers that." |
| 0:07–0:15 | Expand the three inputs briefly, collapse them | "It takes the old OpenAPI contract, the new one, and a small manifest: each workflow step declares the operation it calls and the fields it sends and reads." |
| 0:15–0:22 | Click **Load example**, then **Compare versions** | "Here's a store API going from 1.4 to 2.0. One click." |
| 0:22–0:32 | Summary tiles; the Invoice Export finding is selected, with the diff on the right | "Two workflows are impacted, one shows no impact for its declared dependencies. Invoice Export reads invoice.total from the 200 response, and that field is gone. The diff shows exactly where." |
| 0:32–0:40 | Click the Order Intake `currency` finding | "Order Intake posts orders, but currency is now required and this step doesn't send it. The action is to update the payload." |
| 0:40–0:50 | Open the dependencies input, add `"currency"` to `sends_request_fields`, compare again | "Say the integration team adds currency. Compare again: Order Intake clears, Invoice Export is still flagged." |
| 0:50–0:58 | Pick **Needs review** example, compare | "When the new contract uses $ref or allOf, it doesn't guess. It says Needs review and points to the schema it couldn't read." |
