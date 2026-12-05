# Relay - Operations agent (Phase 6)

## Status

Design for Phase 6, written in REL-68 from the owner decisions in [ADR-0019](../decisions/0019-phase-6-operations-agent.md) and reviewed against the existing design and code the same day. REL-69 built the run record (`agent_runs`, `agent_steps`, `agent_actions`, migration 0009, `app.agent.store`) and the read API (`GET /agent/runs`, `GET /agent/runs/{id}`). REL-70 built the investigation (`app.agent.facts`, `classify`, `recommend`, `runner`, the `agent` compose service; see "Build notes (REL-70)" below); REL-71 built approval, the four allowlisted actions, holds and the fact check of the model's wording (`app.agent.actions`, `app.agent.factcheck`, `app.routing.holds`, migration 0010; see "Build notes (REL-71)" below); REL-72 built the console view (the AI operations agent panel on the console home and the incident page, the operations dashboard, the agent in story mode; see "Live view and replay" below) and fixed the rejection loop (see "Build notes (REL-72)"); REL-74 built the evaluation set (see "Evaluation" below: `eval/`, `scripts/agent_eval.py`, the results in `docs/evaluation/agent-evaluation.md`); REL-77 fixed the lifted-hold loop and gave the model the definitions, and reran the evaluation (see "Build notes (REL-77)"); the rest is not built yet: REL-75 the replay. Each task updates [api-contract.md](api-contract.md), [data-model.md](data-model.md) and [containers.md](containers.md) for what it builds, and this file where the build differs from the design.

## What the agent does

When an incident opens (automatically from the detector, or by hand), the agent starts one run for it and:

1. **Detect**: reads the incident, its processor, how it was opened and its state.
2. **Gather evidence**: processor health over the incident window (from the `health` recorded on each `payment.routed` event, `data-model.md`), the linked payments and their failure reasons with counts, which linked payments can be re-driven, and whether recovery was recorded.
3. **Classify**: computes the cause (the incident summary's rules: `outage`, `timeouts`, `mixed`, `none`) and the severity (SEV1 to SEV3, ADR-0019 decision 4) by rules; asks the local model for its cause, severity and reasoning; keeps the model's answer only when both match the rules, otherwise records the rules answer with the reason (`cause_mismatch` or `severity_mismatch`, as in ADR-0013).
4. **Recommend**: chooses at most one action by the rules below, attaches the rules sentence built from stored facts as its `rationale`, the model's wording as a separate `model_wording` when it passes the fact check (ADR-0019 decision 8), and the computed confidence, and records it as a pending action.

A person approves or rejects the action in the console. An approved action runs once and its result becomes a step. Then the agent evaluates the rules again and may recommend the next action (for example triage, then a hold, then a re-drive, then resolve after recovery), each needing its own approval.

The agent never acts without approval, never chooses an action outside the allowlist, and never sends a payment description to the model (ADR-0012).

## Recommendation rules

Evaluated in order after classification and after every decided action; the first rule that applies wins. Nothing applies means no recommendation, and the step says why.

| Situation | Recommended action |
|---|---|
| The incident is detected | `triage_incident` |
| Triaged, names a processor, no recorded recovery, the other processor is `preferred`, no active hold, severity SEV1 or SEV2 | `hold_processor` (10 minutes) |
| Triaged and at least one linked payment can be re-driven (`received`, or `failed` and retrying) | `redrive_payments` |
| Triaged and recovery recorded | `resolve_incident` |

After a person rejects a recommendation, the agent does not recommend the same action kind again for 30 minutes (the recommendation window, `PROPOSAL_MINUTES`, REL-72). The skipped rule is passed over, the next rule may apply, and the step says so ("A person rejected hold_processor, so it is not recommended again for 30 minutes (until ...)"; `output.skipped_rejected` lists the kinds). A hold a person lifts early counts the same way (REL-77): when a person lifts a hold that an action of the run created (`lifted_by` is neither `expired` nor `incident_resolved`), `hold_processor` is not recommended again for 30 minutes from the lift, and the step says "A person lifted the hold early, so hold_processor is not recommended again for 30 minutes (until ...)". A hold that ended by time or with the incident does not block.

The hold rule does not ask whether the processor is still avoided: once avoided it gets no traffic, its failures age out of the health window and its state returns to `unknown`, which the rules router treats as usable (`api-contract.md`, processor health). That is the case a hold exists for. A re-drive only touches payments the sweeper's re-drive would touch, so after it they move on (or become final) and the resolve rule can fire.

## Run lifecycle

| Run status | Meaning | Final |
|---|---|---|
| `running` | The agent is working on it under a lease | No |
| `waiting` | A pending action awaits a person, or no rule applies yet while the incident is unresolved; no lease is held | No |
| `completed` | The incident is resolved; nothing more to recommend | Yes |
| `failed` | Three attempts ended without finishing (see failure handling) | Yes |

A decision on the pending action (approve, reject or expiry) returns the run to `running`, and the agent claims it again to evaluate the rules. A `waiting` run without a pending action (for example, triaged but recovery not yet recorded) is re-evaluated when its incident changes or every `AGENT_RECHECK_SECONDS` (default 30). A resolved incident completes its run.

## Run record

Stored in PostgreSQL (REL-69). Names are the design; REL-69 records the final ones in `data-model.md`.

- **`agent_runs`**: one row per incident, enforced by a unique constraint on `incident_id`; `status` as above; `attempt` (starts at 1); `lease_expires_at`; `severity`, `cause`, `confidence` once known; `started_at`, `finished_at`.
- **`agent_steps`**: append-only, ordered by `seq` within a run; each step has `attempt`, `kind` (`detect`, `gather`, `classify`, `recommend`, `decision`, `action_result`, `note`), `inputs` (JSON, the facts it used, never a payment description), `output` (JSON), `rationale` (text shown to the viewer), `source` (`rules` or `model`, with the model name), `fallback_reason`, `confidence`, `duration_ms`, `created_at`.
- **`agent_actions`**: `kind` (CHECK on the four allowlisted kinds), `params` (JSON, for example the processor and minutes), `status` (`pending`, `executed`, `failed`, `rejected`, `expired`), `proposed_at`, `expires_at` (`proposed_at` plus 30 minutes), `decided_at`, `decided_by` (the console's label: Relay has one static key, ADR-0002), `decision_reason`, `executed_at`, `result` (JSON). A partial unique index allows at most one `pending` action per run. Approval is not a stored state: an approved action is either `executed` or `failed` when the request returns. `agent_actions.model_wording` (REL-71) holds the model's wording.
- **`routing_holds`** (REL-71): `processor`, `starts_at`, `ends_at`, `lifted_at`, `lifted_by`, `action_id`; a unique index on `lifted_at IS NULL` allows one open hold at a time (see "Build notes (REL-71)").

Final and in-progress states stay distinct in storage, the API and every count: a run is final when `completed` or `failed`; an action is final when `executed`, `failed`, `rejected` or `expired`.

The demo reset truncates every application table, so agent tables are cleared with the rest. Retention: runs of resolved incidents (and, by cascade, their steps and actions) older than `AGENT_RUN_RETENTION_DAYS` (default 30) are deleted by a cleanup step in the `agent` container. Runs only start for incidents that are not resolved, so a deleted run is never created again.

## Failure handling

| Case | What happens |
|---|---|
| Duplicate | The agent starts runs by polling for unresolved incidents without a run and inserting with `ON CONFLICT DO NOTHING` on `incident_id`, so two agents or a repeated poll never create a second run |
| Late | An incident resolved before the agent saw it gets no run. One resolved while its run is open completes the run with a note, and any pending action expires |
| Lost | Nothing depends on a message: the poll finds every unresolved incident without a run, so none is missed |
| Existing incidents at rollout | Unresolved incidents get a run on the first poll; resolved ones never do |
| Crashed agent | A `running` run holds a lease the agent renews while it works. A run whose lease expired is claimed again (`FOR UPDATE SKIP LOCKED`), its `attempt` goes up by one and it restarts from the first step. Every step write names its attempt and is accepted only while the run is on that attempt, so a result from an abandoned attempt never changes the current one. The recommend step reuses a pending action left by an earlier attempt (one pending action per run), so a restart never doubles a recommendation. After 3 attempts the run is `failed` with a note |
| Demo reset during a run | A step write whose run row no longer exists ends that attempt quietly; the next poll starts fresh runs for the new data |
| Model slow or down | Model calls run with a timeout and no database transaction open; on a timeout or error the step uses the rules answer with `fallback_reason` |
| Expiry | Each poll sets `expired` on pending actions past `expires_at` or no longer allowed (the same conditions approval checks, REL-71), records a `decision` step and returns the run to `running`; it also closes holds that ended by time |
| Double approval | Approval locks the action row and accepts only `pending`; a second approval answers 409 and changes nothing |

## Executing actions

Approval runs in two database transactions so that a failure is still recorded:

1. Lock the action row; if it is not `pending`, answer 409. If it is past `expires_at` or its allowlist conditions no longer hold, set `expired` with the reason, commit and answer 409.
2. In the same transaction, apply the effect and set `executed` with the result, then commit. If applying the effect raises, roll back, then in a new transaction set `failed` with the error, and answer 409 with that reason.

Either way a `decision` step and an `action_result` step are written and the run returns to `running`. The effects:

- `triage_incident` and `resolve_incident` call the existing incident transition (REL-34), which already enforces the lifecycle.
- `redrive_payments` applies the sweeper's re-drive to each linked payment that can be re-driven, without waiting for `REDRIVE_AFTER_SECONDS`: `last_driven_at` is set and a `payment.redriven` event appended in one transaction, and the publisher turns the event into a new trigger (ADR-0003, ADR-0008, `api/app/worker/sweeper.py`). The result lists the payments re-driven; zero means the condition changed and the action is `expired` instead.
- `hold_processor` inserts a `routing_holds` row. The rules, adaptive and hybrid strategies check for an active hold first: a held processor gets no new payment while the other is `preferred`, and those payments are routed with reason `held` (a migration adds it to the reason enum and the `payment_events` reason CHECK). The static baseline ignores holds, because it stands for routing without Relay. A hold never applies when it would leave no usable processor. Because a held processor gets no traffic, the detector cannot record its recovery until the hold ends; the run says so when it recommends a hold.

## Isolation

The agent runs in its own `agent` compose service (`api/` image, `python -m app.agent`), with a restart policy and a heartbeat health check like `incidents` (PR-33). It never runs in the payment worker, the explainer or the api process. A test proves a hung model call does not delay payment processing.

## Build notes (REL-70)

The investigation runs as designed; these points are where the build is narrower than, or adds to, the text above.

- **Re-checks stay quiet.** A `waiting` run with no pending action is set back to `running` every `AGENT_RECHECK_SECONDS`, and the claimed attempt re-reads the facts first. When its last step is a `note` and no rule applies yet, it goes back to `waiting` without writing steps or calling the model, so an idle incident does not grow four steps every 30 seconds. When something changed (a decision, recovery, a re-drivable payment) all four steps run again.
- **Expiry covers time and resolution only.** Done in REL-71: the poll also expires a pending action that is no longer allowed ("Build notes (REL-71)").
- **No active hold is not checked yet.** Done in REL-71: `RunFacts.hold_active` reads `routing_holds` and the hold rule checks it.
- **No failures, no model call.** An incident with no linked failure events (for example a manual one with no processor) is classified by rules with `fallback_reason` `no_linked_events`, as the incident summary does; the model is not asked.
- **"Failures linked" in the confidence rule is the linked payments count**, because every linked payment is linked by a failure; the inputs (`agreement`, `cause`, `failures_linked`) are stored on the classify step.
- **Model timeout.** `AGENT_MODEL_TIMEOUT_SECONDS` (default 20, as `EXPLAIN_TIMEOUT_SECONDS`) bounds one call; the agent reads no other model setting and never the API key.
- **Evidence** per step: `detect` stores the incident and how it was opened; `gather` stores the facts below (health samples by state, linked count, failure reasons with counts, re-drivable count, recovery, payments created in the last 15 minutes by status); `classify` stores the confidence inputs and, when the model was not used, what it answered; `recommend` stores the action, its params, the rule and the action id (or `reused`), or a `note` says why no rule applied.

## Build notes (REL-71)

- **One open hold, not one active hold.** `now()` cannot be in an index predicate, so the unique index is on the constant `(true)` `WHERE lifted_at IS NULL`: one *open* hold. A hold that ended by time is closed by the agent loop each poll (`lifted_at = ends_at`, `lifted_by = 'expired'`, a `note` step on the action's run), and the hold action closes any ended hold before it inserts, so a stopped agent never blocks a new hold. *Active* means open and `ends_at > now()`; routing, the facts, the hold rule and the lift endpoint all use it.
- **Lock order.** Approval, reject, the expiry sweep and the completion sweep all lock the run row first, then the action row, so none deadlocks. Approval locks the run row for the whole effect.
- **A run that is `running` stays running.** A decision sets `running` and clears the lease only for a `waiting` run, as the expiry sweep always did. A run an attempt is still working on keeps its lease; that attempt writes its own `waiting` at the end and the next recheck evaluates the new state.
- **Allowlist conditions** (`app.agent.actions.not_allowed_reason`, used by approval and by the poll): every kind needs an unresolved incident; `triage_incident` needs `detected`; `hold_processor` needs the action's processor to be the incident's, no recovery, the other processor `preferred` and no active hold; `redrive_payments` needs at least one re-drivable linked payment; `resolve_incident` needs `triaged` and recovery recorded. An effect that finds its condition gone before changing anything (a re-drive that locked no payment, a transition the lifecycle refuses, a hold that raced another) also ends as `expired` with the reason.
- **The re-drive shares the sweeper's code.** `app.worker.sweeper.redrive_payment` (lock, re-check, `last_driven_at`, `payment.redriven`) is the one place the event is written; the sweeper passes its timed condition, the action passes `redrivable()` (no `REDRIVE_AFTER_SECONDS` wait). The incident transition is `app.incidents.transitions.transition_incident`, used by the incident API and by the two incident actions.
- **Decision 8.** `rationale` is always the rules sentence (`recommend.choose`). `app.agent.factcheck` checks the model's reasoning against four facts (patterns in its docstring: failover, recovery, the failing processor, counts before "payments") and the wording is stored in `model_wording` only when none is contradicted. On a contradiction the `recommend` step has `fallback_reason` `reasoning_contradiction` and `output.contradicted`. Departure from the first design: the `classify` step shows the model's reasoning too, so a contradicting text is replaced there by the rules rationale as well (`source` `rules`, `fallback_reason` `reasoning_contradiction`, the model's answer kept in `output.model_answer`). The recommend step's `source` is always `rules`; the kept wording and the model's name are in its `output`.
- **Other processor's state.** The gather step takes the other processor's state from the latest routed event in the window that records one (adaptive events carry no health snapshot, so they are skipped).
- **A forged kind.** The CHECK makes an off-allowlist kind impossible to store; if the code's allowlist ever disagrees, approval refuses it: the action is set `rejected` (`decided_by` `system`), 409 `action_not_allowed`.
- **Failed actions are final.** `failed` is never retried; the agent proposes a fresh action on its next evaluation.
- **The re-drive wait (review fix).** "Can be re-driven" is `app.worker.sweeper.redrivable()` everywhere (facts, the recommend rule, the allowlist condition, the effect): `received` or retrying `failed`, and `last_driven_at` empty or older than `REDRIVE_AFTER_SECONDS` (the sweeper variable, default 30, on the database clock). A payment just re-driven stays `received` until the worker handles it, so without this the same payments were re-driven three times in six seconds. The effect runs in the `api`, the rules in the `agent`, so both services receive the variable.
- **A hold never outlives its incident (review fix).** When `resolve_incident` executes, and when a run completes because its incident was resolved by hand, `lift_run_holds` lifts every active hold started by an action of that run (`lifted_by` `incident_resolved`). The action `result.lifted_holds` and the run `note` step record it.
- **Fact check, second set (review fix).** `both_processors`: "no healthy processor remained", "neither processor was healthy" and "both processors were down / avoided / failing" are dropped unless a routed event in the window saw both avoided; "both processors were operational / healthy / working" is dropped for any incident that names a failing processor. The live sentences "no healthy processor remained" and "it occurred during a time when both processors were operational" are tests.
- **One compose variable.** `REDRIVE_AFTER_SECONDS` is now also passed to the `api` and `agent` services (same default as the sweeper); nothing else changed in compose.

## Build notes (REL-72)

- **Rejection loop (found while capturing fixtures).** A rejected `hold_processor` was proposed again at once, because rule 2 still applied and the rejected action was no longer pending. `gather_facts` now reads the latest rejection time per action kind of the run (`RunFacts.rejected`, with `as_of`, the gather clock), and `recommend.choose` skips any kind rejected less than `PROPOSAL_MINUTES` ago and goes on to the next rule. The action keeps the rules sentence as its `rationale`; the `recommend` step's rationale adds the sentence that says what was skipped and until when, and a `note` step carries it when nothing else applies. No response shape changed.
- **Routes.** The console reaches the API through `/api/agent/runs`, `/api/agent/runs/[id]` (`after_seq`), `.../actions/[actionId]/approve` and `.../reject`, `/api/routing/holds` and `/api/routing/holds/[id]/lift`. Path ids must be UUIDs (404 otherwise, nothing forwarded); `POST` is same-origin only; the proxy's host rule covers them as every `/api` route.
- **Panel states.** Run: Investigating, Waiting for your approval, Watching: checking again shortly, Completed, Failed, and No open incident: the agent is idle. Actions: Waiting for your approval, Done, Failed, Rejected, Expired. A model that was unreachable, slow or errored is named in its own line. State is shown in words and a symbol, never by colour alone.
- **Rules sentence first.** An action shows its rules sentence, then, only when `model_wording` is present, "The model's wording" below it.


## Build notes (REL-77)

- **Lifted-hold loop (REL-74 finding).** `gather_facts` reads when a person last lifted a hold created by an action of this run (`RunFacts.lifted`, from `routing_holds.lifted_at` where `lifted_by` is not `expired` or `incident_resolved`) and `recommend.choose` treats it as a rejection time of `hold_processor` (the later of a rejection and a lift counts). The step names the lift. No response shape changed.
- **Prompt (REL-74 finding).** `classify.build_prompt` states the ADR-0019 decision 4 severity rules in order and the rules cause, then the run's numbers (linked payments and failure counts by reason, both processors avoided, recovery recorded before the run, manual incident without a processor). It carries no payment description or id; the cross-check and the fact check are unchanged.

## Endpoints and access

Every endpoint requires `X-API-Key` (ADR-0009); REL-69 and REL-71 record them in `api-contract.md` with their error answers.

| Endpoint | Purpose | Errors |
|---|---|---|
| `GET /agent/runs` | Runs, newest first; filters `incident_id` and `status` | 422 for an invalid filter |
| `GET /agent/runs/{id}` | One run with its steps in order and its actions; `?after_seq=n` returns only newer steps, so the console can poll cheaply | 404 unknown run |
| `POST /agent/runs/{id}/actions/{action_id}/approve` | Approves a pending action, runs it and returns the result | 404 unknown; 409 not pending, expired, no longer allowed, or the effect failed |
| `POST /agent/runs/{id}/actions/{action_id}/reject` | Rejects a pending action with a reason | 404 unknown; 409 not pending |
| `GET /routing/holds` | Active holds and the last 20 ended ones | none beyond 401 |
| `POST /routing/holds/{id}/lift` | Ends an active hold early, recording `lifted_by` | 404 unknown; 409 not active |

The console reaches them only through its server routes, which hold the key and follow the ADR-0012 rules: `localhost` or `127.0.0.1` hosts only, and same-origin `POST` for approve, reject and lift. The key never reaches the browser.

## Live view and replay

The console polls `GET /agent/runs/{id}?after_seq=n` about once a second while a run is not final (a waiting run is polled too, so a decision made elsewhere appears), so each step appears as it is written (REL-72). The poll appends only the steps newer than the last one seen and stops when the run is final. A new step gets a short highlight only when the visitor has not asked for reduced motion; the steps list is a polite live region. Until the incident has a run, the panel looks for it every three poll intervals. The operations dashboard reads the incident list, the run list and the holds every three seconds. The replay (REL-75) exports the same run, steps and actions as JSON and plays them back on their recorded timestamps, so the live view and the replay show the same thing.

## Evaluation

REL-74 built the labelled set of seeded scenarios and scores the agent with deterministic deepeval checks, per path (model or rules) with the fallback rate, against a rules-only baseline, with a stated reproducibility tolerance. The scenarios (`simulator/generator/scenarios.py`): `outage-story` (Processor A down), `both-outage` (A and B down, overlapping), `timeout-storm` (A times out on 60% of payments), `decline-spike` (A declines 80%; no incident is expected) and `quiet`. The labels (`eval/scenarios.json`) come from the injected fault, never from the agent's rules. `scripts/agent_eval.py` runs each scenario on a fresh stack (3 model repeats, 1 rules-only run), approves every recommendation like the console, and records the runs under `docs/evaluation/agent-eval/runs/`; `eval/` scores them (cause, severity against the ADR-0019 definition, action rules, step completeness; deepeval 4.3.4, development-only, telemetry off, no AI judge) and writes `docs/evaluation/agent-evaluation.md`, including how often the fact check dropped the model's wording. CI scores the committed runs without a model (job `agent-eval`). How to run it: `eval/README.md`.
