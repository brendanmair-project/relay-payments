# ADR-0019: Phase 6 operations agent: approval before action, fixed steps, deterministic evaluation

Template: claude/decision@1

Status: Accepted  
Decision owner: Brendan  
Date: 2026-11-15  
Supersedes: None  
Superseded by: None

## Context and forces

Phases 1 to 5 detect an outage and route around it (ADR-0014), and explain each failure and incident in plain language with a local model checked by rules (ADR-0005, ADR-0010, ADR-0013). An analyst still has to piece the incident together, decide how bad it is and decide what to do. Phase 6 adds an operations agent that does that work and shows every step, as flagship 2 of the owner's portfolio (workspace `shared/career/PROGRAM-PLAN.md`).

- Audience: a hiring manager watching the replay, and an interviewer who will ask what the agent may do on its own and how its quality is known. Overclaiming ("autonomous") is a stated risk.
- Constraints: free and open source only; no hosted AI (ADR-0010, ADR-0018); the model never sees a payment description (ADR-0012); synthetic data only; a dependency outside the fixed stack needs an Accepted ADR (ADR-0011).
- Model limit: Relay's model is `granite3.3:2b`. A 2B model chooses tools unreliably, and its cause already disagrees with the rules on some timelines (ADR-0013, R18).
- Existing building blocks: incidents with linked payments and a lifecycle of detected, triaged and resolved (REL-34, REL-35); incident summaries cross-checked by rules; processor health; the sweeper's re-drive; the demo reset that truncates every application table.

## Decision

Owner decisions recorded on 2026-11-15 (plan review and REL-68):

1. **Approval before action.** The agent investigates every incident, classifies its severity and recommends a resolution. An action with real effects runs only after a person approves it in the console, and only if it is on the allowlist below. Every step and every decision is recorded.
2. **Fixed steps, local model, rules cross-check.** Code runs the investigation as fixed steps: detect, gather evidence, classify, recommend. The local model writes the reasoning and proposes the cause and severity. When the model's cause or severity differs from the rules, the rules answer is used and the reason is recorded, as in ADR-0013. A run therefore completes and repeats with the model unreachable. The action itself is chosen by rules from the classification, never by free model text.
3. **Action allowlist** (owner accepted all four):

   | Action | Effect | Allowed when | Undo and expiry |
   |---|---|---|---|
   | `triage_incident` | Moves the incident from detected to triaged | The incident is detected | None: the lifecycle only moves forward |
   | `hold_processor` | New payments go to the other processor for a set time (default 10 minutes, at most 60), with the routed reason `held` | The incident names a processor, has no recorded recovery, the other processor is `preferred`, and no hold is active | Ends on time; can be lifted early; never applies when both processors would be held; the static baseline strategy ignores holds |
   | `redrive_payments` | Re-drives the incident's linked payments that can be re-driven (`received`, or `failed` and retrying) now, through the sweeper's re-drive path | At least one linked payment can be re-driven | None needed: the state-guarded worker never repeats a captured payment (ADR-0008); stuck `routed` or `authorized` payments stay with the sweeper's timeout |
   | `resolve_incident` | Moves the incident from triaged to resolved | The incident is triaged and Relay recorded its recovery (`recovered_at` set) | None: the lifecycle only moves forward |

   A pending recommendation expires 30 minutes after it is proposed, or as soon as it is no longer allowed (for example, the incident was resolved by hand); the agent sets `expired` on time, and approval checks both.
4. **Severity: SEV1 to SEV3** (owner choice), from fixed rules on stored facts, checked in this order:
   - SEV1: no healthy processor remained (a `payment.routed` event in the incident window recorded both processors as `avoided`), or 50 or more payments are linked.
   - SEV3: fewer than 10 linked payments, recovery already recorded before the run, or a manual incident that names no processor.
   - SEV2: every other incident: one processor failed while failover kept payments moving.
   The incident window is the one the incident links over: from `opened_at` minus the health window to `recovered_at` or `resolved_at`, or now while neither is set (`data-model.md`, `incident_payments`).
5. **Confidence is computed, never self-reported.** Each recommendation carries `high`, `medium` or `low`: `high` when the model and the rules agree (or the model was not used and the cause is a single reason) and at least 10 failures are linked; `low` when fewer than 3 failures are linked, or the model disagreed and the evidence is mixed; `medium` otherwise. The inputs are stored with the run.
6. **Evaluation without an AI judge.** Quality is measured on a labelled set of seeded incident scenarios with deterministic checks (cause, severity, recommended action, step completeness), scored with deepeval as a development-only dependency. Before REL-74 uses it, its exact version and the licence at that version are recorded in this ADR. Results are reported per path (model answer used against rules answer used) with the fallback rate, against a rules-only baseline, with a reproducibility tolerance.
7. **Phase 6 ends with a static hosted replay** (console, story mode, an operations dashboard and the agent's steps) prepared for Cloudflare Pages. It holds recorded data only: no backend, key or model. Publishing it needs the owner's yes.

8. **Amendment 2026-11-15 (owner, after the REL-70 live check): rules first, model wording fact-checked.** In the live outage story the model's cause and severity matched the rules, so its answer was kept, yet its reasoning said "no failover occurred" although failover worked: matching labels do not make the prose true. Therefore every recommendation leads with the rules sentence built from stored facts. The model's wording is stored as a separate field, shown below the rules sentence and labelled as the model's, and is dropped, with the recorded reason `reasoning_contradiction`, when it contradicts a stored fact: whether failover happened, whether recovery was recorded, which processor failed, and the linked counts. REL-71 builds the check, REL-72 the display and REL-74 measures how often wording is dropped.

9. **Amendment 2026-11-16 (owner, REL-74): deepeval isolated, telemetry off.** Library approval: `deepeval` 4.3.4, licence Apache-2.0 (checked on PyPI at that version on 2026-11-16), for the agent evaluation only. Its 32 runtime dependencies include PostHog telemetry (on by default; PostHog was rejected for Relay in ADR-0006), the `openai` client, OpenTelemetry and gRPC, none of which the deterministic metrics need. Therefore it is pinned in its own evaluation requirements file and CI job, never in the api image or the api's development requirements, always runs with `DEEPEVAL_TELEMETRY_OPT_OUT=1`, needs no network or API key, and is covered by the dependency audit.

10. **Amendment 2026-11-16 (owner, REL-74 findings): a lifted hold counts like a rejection, and the model is given the definitions.** In the REL-74 trial a person lifted each hold once the outage ended and the agent proposed `hold_processor` 27 times in about 70 seconds, because the hold rule applied again while recovery was not recorded. Therefore a hold that a person lifts (`lifted_by` neither `expired` nor `incident_resolved`) and that an action of the run created blocks `hold_processor` for that incident for 30 minutes, as a rejection does, and the step says so. Separately, the 2B model answered SEV1 for 26 linked payments in 19 of 21 classify steps because its prompt gave it a one-line gloss of each severity, not the rule. Therefore the prompt now states the decision 4 rules in order (SEV1, then SEV3, else SEV2, with the numbers 50 and 10) and the rules cause, followed by the run's numbers (linked payments, failure counts by reason, whether both processors were avoided, whether recovery was recorded before the run, whether the incident is manual without a processor), and still never a payment description or id. The cross-check and the fact check are unchanged: the rules answer is what is stored. REL-77 reran the evaluation and reports the effect in `docs/evaluation/agent-evaluation.md`.

The design that implements these decisions is `docs/architecture/ops-agent.md`.

## Alternatives considered

| Option | Benefits | Costs and risks | Decision |
|---|---|---|---|
| Propose only; a person takes every action by hand | Safest | The demo shows less, and the approval-then-act loop is the point of the flagship | Rejected by the owner |
| Act on low-risk steps without approval | More impressive | Harder to defend in an interview; one wrong automatic action undermines trust | Rejected by the owner |
| The model chooses its next tool | Reads as "more agentic" | A 2B model calls tools unreliably, so runs vary and fail | Rejected by the owner |
| A larger local model (about 7B) | Better tool choice and text | More memory, a new licence check and an ADR-0010 change | Rejected for Phase 6 |
| A local AI judge for the evaluation | Grades the text's quality | A 2B judge is weak evidence | Rejected by the owner |
| Four plain-word severity levels | Familiar to non-engineers | One more boundary to define and defend | Rejected by the owner |

## Consequences

Positive:

- Every claim about the agent is checkable: what it may do is a fixed list, nothing runs without approval, and each step shows its evidence and whether the model or the rules answered.
- The agent works and repeats with the model down, so CI and the replay need no model.

Negative and tradeoffs:

- `hold_processor` changes routing: a new routed reason `held` (a migration of the reason CHECK), a hold table read by every routing strategy, and a hold delays the detector's recovery (no traffic reaches the held processor until the hold ends). The design records this.
- With a 2B model, many answers may come from the rules. REL-74 reports that rate instead of hiding it.
- Relay has one static API key, so "who approved" is recorded as the console's label, not a person's identity (ADR-0002, single merchant).

Operational impact:

- A new `agent` compose service in the api image, with a restart policy (REL-70). New tables join the demo reset automatically, because it truncates every application table.

## Validation and review

- Validate with: REL-69 to REL-72 tests (one run per incident, idempotent approval, allowlist refusals, hold expiry); REL-74's evaluation results; the Phase 6 exit review (REL-76).
- Revisit when: an action is added or removed, the model changes (ADR-0010), the evaluation shows the rules answer most runs, or a public demo needs live actions.
- Owner: Brendan.
