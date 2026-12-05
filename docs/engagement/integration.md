# Integration: Northwind's data to Relay

Northwind Outfitters and its fields are **Simulated**. The Relay side of every mapping below is real and cites its file. Sources read for this page: [api-contract.md](../architecture/api-contract.md), [data-model.md](../architecture/data-model.md), [ADR-0009](../decisions/0009-phase-1-owner-decisions.md), [ADR-0012](../decisions/0012-phase-1-review-decisions.md), `api/app/worker/processor.py` and `api/app/routing/config.py`.

## What Relay can and cannot take today

Relay owns the payment from creation: `POST /payments` creates it, the worker drives it through a processor, and every state change appends a row to `payment_events` ([ADR-0003](../decisions/0003-payment-event-history.md)). Its two processors are simulated and reached over HTTP at `settings.simulator_url` (`api/app/worker/__main__.py`, `api/app/worker/processor.py`). Two consequences for a real merchant:

| Gap | Why it matters | What closing it takes |
|---|---|---|
| No endpoint accepts an outcome that happened elsewhere | Relay cannot yet record "Northwind's primary acquirer declined this order" after the fact | A processor adapter: a small service that implements the simulator's `POST /processors/{a,b}/authorize` and `capture` contract ([api-contract.md](../architecture/api-contract.md), Simulator APIs) in front of Northwind's two acquirers. Not built; it is Tomas Weber's (Simulated) workstream and would need an ADR (single merchant and simulated processors are ADR-0002 decisions) |
| One merchant, one static API key | Fine for one customer; no per-user identity | `decided_by` records a label, not a person ([ADR-0002](../decisions/0002-positioning-and-business-problem.md), [api-contract.md](../architecture/api-contract.md)); Northwind's ops tool must pass the approver's name as `decided_by` and keep its own log |

Because of the first gap, this engagement's evaluation and shadow period use Relay's simulator as the processor, and Northwind's orders are replayed into `POST /payments` with the reference below. Nothing in this folder claims Relay has processed a real payment.

## Field mapping: order and payment to `POST /payments`

Request body and rules: [api-contract.md](../architecture/api-contract.md), "`POST /payments`". Unknown fields return 422, so every Northwind field either maps or is dropped.

| Northwind field (Simulated) | Relay field | Rule and decision |
|---|---|---|
| `order_total` (decimal, for example 82.00) | `amount_minor` (integer) | Multiply by 100 for USD, EUR and GBP and round half up; 1 to 1,000,000,000,000. Money is never a float ([AGENTS.md](../../AGENTS.md) invariants; JPY has 0 digits but Northwind sells in USD, EUR and GBP only) |
| `currency` | `currency` | Must be `USD`, `EUR`, `GBP` or `JPY`; anything else is 422 ([ADR-0009](../decisions/0009-phase-1-owner-decisions.md) decision 1) |
| `order_ref` (for example `NW-100482`) | `reference` | 1 to 64 characters of letters, digits, `-`, `_`, `.`; not unique. Relay's simulator seeds draws on it ([ADR-0012](../decisions/0012-phase-1-review-decisions.md)), so a replay of the same orders repeats |
| `order_id` plus `payment_attempt` | `Idempotency-Key` header | 1 to 255 printable ASCII characters. A retry of the same body returns the first response with `Idempotent-Replayed: true`; the same key with a different body is 409 `idempotency_key_reused`; keys expire after 24 hours |
| `order_note`, customer name, email, address | `description`, or dropped | **Dropped by default.** `description` (up to 200 characters) is never sent to the model ([ADR-0012](../decisions/0012-phase-1-review-decisions.md)) but is stored and returned; Security (Simulated) asked that no customer data go in it. Send the order number only if Northwind wants it visible in the console |
| Card number, expiry, CVV | none | Never sent. Relay stores no card data by design (AGENTS.md invariants) |

## Field mapping: processor results to Relay's event schema

Event types, `reason` values and which event carries what are in [data-model.md](../architecture/data-model.md) ("Reason values"). The check constraint on `payment_events.reason` allows only the listed values, so Northwind's raw codes must be translated first.

| Northwind processor result (Simulated) | Relay event and reason |
|---|---|
| Primary or backup acquirer chosen | `payment.routed`, reason `initial`, `failover`, `retry`, `static`, `adaptive` or `held`; carries `data.health` for both processors |
| Authorization approved | `attempt.authorize_result` with `data.result` approved, then `payment.authorized` |
| Declined: insufficient funds, "do not honor", card expired | `payment.declined` with reason `insufficient_funds`, `do_not_honor` or `card_expired` (final). Any other decline code: map to `do_not_honor` and keep the raw code in Northwind's own log |
| Timeout from the acquirer | `payment.failed` with reason `timeout` (retried on the other processor when not final) |
| Acquirer unreachable or 5xx | `payment.failed` with reason `outage` |
| Capture rejected after an approved authorization | `payment.failed` with reason `capture_failed` |
| Capture confirmed | `payment.captured` (final), then `payment.final` |
| Result arriving after the attempt moved on | `attempt.late_result` with reason `stale_attempt` or `after_timeout`; never dropped ([ADR-0012](../decisions/0012-phase-1-review-decisions.md)) |

Declines are not errors. Relay's processor health counts only `payment.failed` events (timeout, outage, capture_failed) over the window, so a decline spike never opens an incident ([api-contract.md](../architecture/api-contract.md), `GET /processors/health`). Northwind's pain point 4 depends on this, and the evaluation includes a decline-spike case for it.

## What Northwind reads back

| Need | Relay endpoint | Notes |
|---|---|---|
| Payment timeline for an analyst | `GET /payments/{id}` (payment plus every event in `seq` order) | List with `GET /payments`, filtered by `status`, `processor`, `is_final`, keyset paging |
| Plain-language reason for a failed payment | `GET /payments/{id}/explanation` | `source` `model` or `rules`, with `cross_check` saying whether the rules agreed |
| Which processor is healthy | `GET /processors/health` | `preferred`, `avoided` or `unknown` per processor |
| Incidents and their summary | `GET /incidents`, `GET /incidents/{id}`, `GET /incidents/{id}/summary` | One open incident per processor at most |
| What the agent saw, decided and recommends | `GET /agent/runs`, `GET /agent/runs/{id}?after_seq=n` | Steps and actions; poll cheaply with `after_seq` |
| Approve, reject, lift | `POST /agent/runs/{id}/actions/{action_id}/approve`, `.../reject` (reason required), `POST /routing/holds/{id}/lift` | Approval runs the action once; a second approval is 409 |
| Push status to Northwind's chat or ticketing | Webhooks: `POST /webhooks/subscriptions` | Six lifecycle event types only; signed `Relay-Signature` header; the receiver drops repeats by `Relay-Event-Id`; the host must be in `WEBHOOK_ALLOWED_HOSTS` ([api-contract.md](../architecture/api-contract.md) Webhooks, [webhooks.md](../guides/webhooks.md)). Agent events are not webhook types, so ops chat is fed by polling `GET /agent/runs` |
| A client library | `relay-sdk` ([sdk.md](../guides/sdk.md)) | Python; mock transport for Northwind's own tests |

Every endpoint needs `X-API-Key`. Northwind's ops console must call Relay from a server, never the browser, as Relay's own console does ([ADR-0012](../decisions/0012-phase-1-review-decisions.md)).

## Data-quality checks (run before a record is sent)

Each check has an owner and a reject path. A rejected record goes to a quarantine file with the reason; it is never silently dropped or "fixed".

| # | Check | Why | On failure |
|---|---|---|---|
| Q1 | `amount_minor` is a positive integer within 1 to 1,000,000,000,000, computed from a decimal string, not a float | Relay rejects anything else (422) and money must not drift | Quarantine; count in the daily report |
| Q2 | `currency` is one of the four supported codes | 422 otherwise | Quarantine; ask Finance if a new currency appears (needs an ADR) |
| Q3 | `reference` matches `^[A-Za-z0-9._-]{1,64}$` | Same pattern the simulator enforces | Sanitise by replacing disallowed characters with `_`, and record the original |
| Q4 | `Idempotency-Key` is unique per order and attempt, and stable across retries | A retry must replay, not duplicate | Block the batch if two different orders share a key |
| Q5 | No free text beyond the order number leaves Northwind | Privacy and ADR-0012 | Strip and alert; stop the feed if repeated |
| Q6 | Timestamps are UTC and monotonic per order (received before routed before final) | Relay orders events by `seq` and by `occurred_at`; out-of-order input breaks time windows | Hold the order until its earlier events arrive, up to 10 minutes, then quarantine |
| Q7 | Processor results use the decided reason list | The database CHECK rejects other values | Map by the table above; unmapped codes become `do_not_honor` and are counted |
| Q8 | Volume per hour is within 50% of the same hour last week | A silent feed gap looks like "no failures" and would starve the health window | Alert Tomas Weber's team; the agent's runbook step 1 checks feed freshness |
| Q9 | Both processors appear in the feed every hour | Relay's health needs `HEALTH_MIN_ATTEMPTS` (default 5) attempts in a window of `HEALTH_WINDOW_SECONDS` (default 60) before a processor can be `avoided` (`api/app/routing/config.py`); a processor with no traffic stays `unknown` | Alert; tune the window with Northwind's traffic before go-live |
| Q10 | Daily reconciliation: count and sum of captured amounts per currency in Relay equals Northwind's ledger | Catches loss and duplication | Open a ticket; hold go/no-go gates until two clean days |

## Test of the mapping

No test was run against Northwind data (there is none). The mapping is checked against the repository by reading the contract and data-model files cited above. The first real test is the shadow period's reconciliation (Q10) in [rollout.md](rollout.md).
