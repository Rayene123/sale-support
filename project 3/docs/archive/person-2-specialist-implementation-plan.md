# Person 2 — Detailed implementation plan for The Specialist

Prepared: 17 November 2026

## 1. Your objective

Finish the product/data tool layer and connect human-approved actions to the
**dedicated Supabase sandbox**. Then add the bounded product researcher needed
for the Specialist direction. Reuse the existing implementation instead of
rewriting Person 1's graph.

A successful delivery lets the team research products, display an exact order,
record a legitimate approval, create that order once, and queue its notification
once—even if a response is lost and the operation is retried.

No real retailer checkout, payment, email or SMS is part of this work.

## 2. Read this before starting

### Baseline and branches

- Inspected shared baseline: `origin/master` at `adcffb6`.
- The active live catalog code now searches **Tunisianet**. The filename
  `agent/tools/mytek.py` and `search_mytek_products` compatibility alias remain.
  Do not assume the alias searches MYTEK; document the actual source.
- Person 1 fixes are currently local on `codex/project3-person1-fixes`, not yet
  pushed. Ask for that branch before integration. Do not assume you can fetch it
  until it is published.
- The larger Specialist documentation is also a proposed next-stage direction;
  it is not proof that coordinator/researcher/verifier agents already exist.
- Preserve Person 1's existing function names, operation-ID conventions and
  public `run_operator(...)` interface unless you agree a change together.

### Existing work to extend

| File | Existing responsibility | Your next work |
|---|---|---|
| `agent/tools/schemas.py` | Strict tool input models and product filters | Freeze exact contracts; add detail/revalidation models |
| `agent/tools/reads.py` | Ticket/customer/order reads | Validate ownership and stable JSON results |
| `agent/tools/mytek.py` | Catalog parsing and Tunisianet retrieval | Harden retrieval, expose exact product-detail refresh, add fixtures |
| `agent/tools/writes.py` | Validated transactional write RPC adapters | Verify real SQL contracts, conflicts, failure/replay behavior |
| `agent/tools/dispatcher.py` | Allowlisted graph-to-tool adapter and approval lookup | Preserve contract; support refreshed evidence and retry-safe approval resolution |
| `sandbox/store.py` | Environment validation, store access and fault hooks | Extend narrowly for approvals/receipts if needed |
| `sandbox/schema.sql`, `seed.sql` | Database setup and fixtures | Prove clean bootstrap and reconcile prerequisites |
| `sandbox/migrations/002_approved_commerce_writes.sql` | Approval-bound commerce SQL | Deploy/test on isolated sandbox; inspect transaction/security behavior |
| `sandbox/migrations/003_tunisianet_order_sources.sql` | Retailer-source changes | Apply after dependencies and verify source rules |
| `sandbox/reset.py` | Explicit sandbox reset | Reset approvals, operations, orders and outbox consistently |
| `tests/test_tools.py`, `test_sandbox.py` | Offline tool tests | Add contract, fault and opt-in database coverage |
| `docs/tool-contracts.md`, `PERSON2_HANDOFF.md` | Team integration instructions | Replace stale claims with actual behavior and evidence |

The old handoff says live search is disabled and some graph adapters are missing.
Parts of that document are stale. Verify against the current code before copying
its status into your report.

## 3. Responsibilities and boundaries

**You own:** catalog tools, product evidence, the researcher, typed inputs/outputs,
sandbox schema/store, approval persistence primitives, transactional writes,
idempotency, faults and reset.

**Person 1 owns:** graph routing, checkpoints, approval pauses, deadlines, step
budget and decisions about retry/research/clarification.

**Person 3 owns:** requirement/compatibility rules, verifier agent and independent
evaluation. Give them product facts and deterministic fixtures.

**Person 4 owns:** authenticated application interaction, customer/admin pages,
tracing and release integration. Agree the identity/session boundary with them.

You cannot finish a trustworthy approval flow by changing database code alone.
Your persistence API needs trusted server-side identity and a proposal loaded
from Person 1's checkpoint. Coordinate those two seams explicitly.

## 4. Phase A — Freeze contracts before connecting writes

### A1. Publish exact examples

Update `docs/tool-contracts.md` with valid input, successful output, failed output
and retry policy for every tool. Keep low-level results consistent:

```python
# Low-level tool success
{"success": True, "data": {...}}

# Low-level tool failure
{"success": False, "error": "operation_conflict",
 "message": "Operation ID was used with different content.", "retryable": False}
```

The current dispatcher unwraps successful record reads and raises
`ToolDispatchError` for unsuccessful tool results. Catalog results may retain
the envelope. Document this deliberately; do not make the graph guess shapes.

### A2. Preserve action identities

- Order: base proposal operation ID.
- Ticket update: `<operation_id>:ticket`.
- Notification: `<operation_id>:notification`.
- `run_id`: checkpoint identity.
- Graph payload `approved_by`: currently a run reference, **not** an actor or
  approval credential.
- `approval_id`: trusted database approval identifier, never supplied by a model.

### A3. Agree approval policy

The pushed prototype allows customer confirmation for product orders and admin
approval for support tickets. The proposed Specialist plan requests admin
approval for orders too. Resolve this with Persons 1 and 4 before wiring writes.
Make the policy explicit and test it. A hidden customer ID or separate `/admin`
page is not authentication.

**Exit:** all owners can explain one concrete order + notification payload and
how it is approved. No API keys, customer addresses or private records appear
in examples.

## 5. Phase B — Make the database reproducible

### B1. Inventory SQL dependencies

Inspect existing tables and RPC signatures before changing anything. The code
references `execute_support_write`, and the migrations assume existing tables
such as `approval_records`. Confirm every prerequisite is versioned. If an RPC
exists only in the deployed sandbox, add its reviewed definition to migrations
so a clean database can reproduce the same behavior.

Do not overwrite unknown deployed functions blindly. Compare definitions and
create a new migration for changes.

### B2. Verify sandbox-only configuration

`SandboxStore.from_env()` already requires `SUPABASE_URL` to match
`SUPABASE_SANDBOX_URL`, and reads `SUPABASE_KEY`. Keep the service-role key in
server-side ignored environment configuration. Never expose it to the browser,
model input, graph state, traces or committed fixtures.

Before applying SQL or resetting data, verify the resolved project is the named
dedicated sandbox. The matching URL setting prevents accidents; it does not
prove that the operator entered the right project.

### B3. Verify schema and reset

Keep clients, tickets, orders, approval records, notification outbox and operation
receipts consistent. Verify migrations in dependency order on a disposable test
database. Retain the distinction between original seed orders and newly created
sandbox orders.

Reset must clear generated orders, outbox messages, approval rows, operation
history and injected faults, then restore documented fixtures. The current
reset expects 10 customers, 10 orders and 12 tickets; reconcile those counts
with the actual seed data rather than silently weakening checks.

```powershell
# From project 3, only after checking the configured sandbox target:
python -m sandbox.reset --supabase
```

**Exit:** a clean bootstrap and two resets produce the same fixture state.

## 6. Phase C — Complete trusted approval persistence

### C1. Add a small approval service

Suggested new module: `sandbox/approvals.py`. These names are proposed APIs, not
existing functions:

```python
class ApprovalService:
    def record_proposal_approval(self, *, actor, run_id, proposal,
                                 expires_at):
        """Validate trusted identity and persist exact action approvals."""

    def lookup_action_approval(self, action, operation_id, run_id, payload):
        """Resolve an existing approval; never create one during a tool call."""
```

The application obtains `actor` from its authenticated server-side session and
loads `proposal` from the checkpoint. Neither comes from arbitrary form fields.
Validate actor permissions, case ownership, proposal identity and deadline.

### C2. Construct the exact approved action payloads

Build payloads in one shared helper so approval and execution cannot disagree
about omitted fields, nulls, decimal representation, notification subject or
customer/ticket references. Agree that helper with Person 1.

For an order:

- `customer_id`, exact item IDs/names/quantities/prices/source URLs;
- exact total and source evidence IDs;
- separate notification payload with its exact channel/message/subject;
- correct operation ID and run binding for each action.

Inspect `record_commerce_approval` and `execute_approved_commerce_write` in the
migration and match their actual signatures. Avoid inventing parallel approval
tables or bypassing their payload comparisons.

Persist the approval bundle atomically, or explicitly handle an interrupted
bundle so no graph resume happens until every required approval exists. A
repeated submission of the same decision should be safe; changed content under
the same operation ID must conflict.

### C3. Connect application approval to graph resume

The intended sequence is:

```text
load trusted checkpoint proposal
→ authenticate and authorize human decision
→ validate proposal identity and expiry
→ persist exact action approvals
→ resume existing graph with decision + operation ID
→ dispatcher resolves approvals
→ SQL independently validates and writes
```

Build the real dispatcher once using the existing API:

```python
store = SandboxStore.from_env()
executor = make_tool_executor(
    approval_lookup=make_sandbox_approval_lookup(store),
    store=store,
)
```

Supply this same store/dispatcher on start and resume. Replace the local demo
adapter only in a deliberately configured sandbox mode. Keep a separate labelled
simulation mode for classmates without credentials; never silently fall back to
simulated success after a database failure.

### C4. Reconcile expiry and replay

The local Person 1 patch gives proposals a 15-minute deadline. Database approval
expiry must not exceed the graph proposal deadline. SQL remains authoritative.

Inspect `make_sandbox_approval_lookup`: it currently filters `status=approved`.
Test whether SQL marks applied approvals consumed/executed. A lost response may
require replay after that transition. Safe replay must return the original
receipt without granting permission for a new effect; do not simply relax all
approval-state checks. Agree how expired approvals permit receipt retrieval
without permitting a fresh write.

**Exit:** approved exact actions work; missing, forged, expired, wrong-customer,
wrong-run and modified approvals create no new effects.

## 7. Phase D — Prove transactional writes and recovery

Extend the existing SQL/RPC path rather than implementing read-then-insert
idempotency in Python.

For every action, SQL must:

1. Validate the action, target ownership and exact approved payload.
2. Look up the operation identity safely under concurrency.
3. Return the existing receipt for an identical replay.
4. Reject different content under the same identity.
5. Persist the effect and receipt in the same transaction.

Two concurrent identical requests must create one order/outbox row. Two requests
with one operation ID and different payloads must not both succeed.

Inject failures before persistence and after commit but before the response
reaches the graph. Use `SandboxStore.before_write` / `after_write` and actual
transaction tests where appropriate. Verify receipts from database rows, not
just an assistant message saying “completed”.

The Person 1 patch retries unfinished notifications after a known successful
order. A lost order response may leave no graph receipt even though SQL committed.
Test that case jointly with Person 1: durable operation lookup/replay must resolve
the uncertainty before creating a new proposal or order. This remains a separate
case from a known partial completion.

**Exit:** identical replay, conflicts, concurrent execution and response loss
are verified against Postgres, not only mocked RPC responses.

## 8. Phase E — Reliable catalog evidence and exact refresh

### E1. Search and details

Keep `search_tunisianet_products(query, criteria=...)` stable. Add a dedicated
product-details capability so revalidation does not depend on a product appearing
again in the first page of search results. Suggested contract:

```python
get_product_details(product_id: str, source_url: str) -> dict
```

Accept only validated public retailer URLs associated with the candidate.
Validate redirects as well as initial URLs, restrict supported hosts/schemes,
and reject private/local destinations. Keep bounded response size, request count,
timeout and rate limits. Respect published access rules; blocked retrieval must
return a typed failure rather than attempt to bypass it.

### E2. Preserve useful facts

Return product ID, retailer/source URL, retrieval timestamp, price/currency,
availability, and normalized specifications. Missing facts remain unknown.
Track evidence for compatibility-relevant fields such as ports, resolution,
RAM, storage and power requirements. Do not let arbitrary product text change
agent policy.

Use Decimal or an agreed fixed minor-unit representation for TND arithmetic;
agree precision/rounding with existing SQL and Person 1 before changing schemas.
Do not introduce float discrepancies between approval and execution payloads.

### E3. Revalidate an approved proposal

Proposed helper: `revalidate_order_items(items)` returning fresh evidence and a
structured list of changes. Re-fetch the exact selected products, compare IDs,
source, quantities, prices, stock and required specifications. Never substitute
a different product automatically.

Changed or unknown required facts block new effects. Person 1 handles the new
proposal and fresh approval. Cache ordinary research if helpful, but do not use
stale cache entries to claim an execution-time refresh succeeded. Record an
explicit freshness policy; read-only scraping cannot reserve inventory.

**Exit:** changed price, out-of-stock, missing product, unknown price and blocked
detail retrieval all produce clear outcomes with no unapproved write.

## 9. Phase F — Add the bounded researcher

Do this after the tool/approval foundation works. Suggested new file:
`agent/researcher.py`, with tests in `tests/test_researcher.py`.

```python
research_products(requirements, *, tool_executor, budget) -> ResearchResult
```

Agree exact types with Persons 1 and 3. Inputs include purpose, total budget,
hard constraints, preferences and existing equipment. Outputs include candidates,
evidence IDs, trade-offs, unresolved questions and consumed budget.

The researcher may select search/detail calls, refine a query and compare
candidates. It must not silently relax hard constraints, decide admin approval,
write orders or run indefinitely. Tool arguments are validated before execution.
Its calls consume Person 1's shared budget, not a new private budget per retry.
Person 3's verifier owns final requirement/compatibility findings.

Use deterministic fake model decisions in ordinary tests. Any paid model test
requires a separately enabled mode and an agreed spending cap; do not run a
benchmark on the professor's key while its budget status is unresolved.

## 10. Test checklist

| Area | Required cases |
|---|---|
| Schemas | malformed types, negative/invalid prices, quantities, extra fields, wrong IDs |
| Catalog | saved pages, missing fields, localized prices, duplicate products, blocked URLs, unsafe redirects, timeout, excessive response size |
| Evidence | source and timestamp present; unknown facts not invented; hostile description stays data |
| Approval | legitimate actor, unauthorized actor, wrong case/run, altered payload, expiry, rejection, duplicate submission |
| Writes | order/outbox receipts match exact approval; ownership and total checks |
| Replay | identical retries, conflicting payload, concurrent same-ID requests |
| Recovery | failure before write, lost response after commit, order succeeds/notification fails, receipt retrieval after approval consumption |
| Reset | restores seed state, clears generated records and operation/approval history |
| Researcher | refines failed search, respects constraints, stops on budget, reports unknowns, never writes |
| Integration | real dispatcher + graph + isolated Postgres; no simulated success substituted |

Keep default `python -m pytest -q` offline. The Person 1 patch blocks socket
connections in ordinary tests. Create an explicit integration option/marker and
adjust that guard deliberately for opted-in sandbox tests only. A marker alone
does not bypass the guard or prove sandbox targeting. Keep live retailer tests
separate from database integration so one opt-in does not enable both.

## 11. Suggested pull requests

1. **Contracts and bootstrap:** current-source documentation, missing SQL
   prerequisites, reset verification and typed examples.
2. **Trusted approvals and writes:** approval service, exact payload helper,
   application integration seam and database replay/concurrency tests.
3. **Catalog reliability:** saved fixtures, product details, structured
   revalidation and bounded retrieval.
4. **Researcher:** structured delegated research and deterministic tests.
5. **Integration evidence:** end-to-end sandbox run, failure recovery, updated
   handoff and measured limitations.

Do not wait until everything is complete to share interfaces. Give Person 1 the
approval/payload contracts first; give Person 3 saved product fixtures early.

## 12. Final handoff / definition of done

Deliver code, migrations, seed/reset instructions, contracts, tests and a short
record of exactly what ran. Include:

- fresh database setup steps and required environment variable names, no values;
- one approved order and one notification receipt;
- rejection proving no writes;
- altered/expired approval rejection;
- repeat and concurrent operation evidence showing no duplicates;
- recovery after an injected failure, including commit-with-lost-response;
- fresh product evidence and blocked stale proposal example;
- researcher input/output and supported specification fields;
- commands for offline, database-integration and live-catalog tests separately;
- remaining gaps, including which parts were mocked or not deployed.

The goal is not “all unit tests pass”. It is a reproducible chain from a trusted
human decision to exact, recoverable sandbox effects, supported by reliable
product evidence and a bounded researcher.
