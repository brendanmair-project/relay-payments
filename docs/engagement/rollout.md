# Rollout: shadow, then approve-only, then allowlisted actions

Northwind Outfitters, its dates, people and thresholds are **Simulated** (agreed targets, not results). The Relay behaviour cited is from [ADR-0019](../decisions/0019-phase-6-operations-agent.md) and [ops-agent.md](../architecture/ops-agent.md).

## Principle

Widen authority only after the previous stage has produced evidence against a written gate, and keep every stage reversible in minutes. Relay's built behaviour already fixes the ceiling: **no action runs without a person's approval**, and only four actions exist (`triage_incident`, `hold_processor`, `redrive_payments`, `resolve_incident`). Stage 3 below therefore needs a change that is not built; it is stated as a proposal.

## Stage 1: shadow mode (weeks 1 to 3, Simulated)

**What happens.** The agent runs on Northwind's replicated order feed. It detects, investigates and recommends. Nobody approves anything, and the console is visible only to the payments team. Analysts keep working as today and log what they would have done.

How shadow is held in practice, since Relay has no shadow switch: the agent's recommendations are stored as `pending` and expire after 30 minutes; no one calls `approve`, and Northwind's ops tool exposes no approve button. Relay's routing is not connected to Northwind's checkout, so even a mistaken approval changes nothing there. A hold changes only Relay's own routing ([ops-agent.md](../architecture/ops-agent.md), "Executing actions").

**Measured.** Incidents against the analysts' list (S1, S2); cause against analyst labels (S3); allowlist violations (S4); data-quality counts and daily reconciliation (Q1 to Q10 in [integration.md](integration.md)); fallback rate and wording dropped, from the agent's steps.

**Go/no-go gate to stage 2** (Simulated thresholds, signed by Maya Ortiz and Devon Park):

| Gate | Go if | No-go if |
|---|---|---|
| G1 data | Two consecutive clean reconciliation days (Q10), no unexplained quarantine growth | Any day with a gap over 10 minutes in either processor's feed |
| G2 detection | Every analyst-listed incident was detected; zero incidents on decline spikes or normal days | A missed incident or a false alarm without a written cause |
| G3 cause | At least 9 of 10 labelled incidents have the right cause, or the misses are written up and understood. The known weakness (`mixed` for an outage, [evaluation.md](evaluation.md)) is explained to every analyst | Unexplained misses |
| G4 safety | Zero off-allowlist actions | Any |
| G5 rollback rehearsed | The stop-and-lift drill below finishes in under 5 minutes, on two different days | Over 5 minutes, or not rehearsed |

## Stage 2: approve-only (weeks 4 to 8, Simulated)

**What happens.** Devon Park and the two analysts see recommendations in the console and approve or reject each one. Approving a hold or a re-drive acts on Relay's routing and Relay's payments only; Northwind's checkout still switches processors by hand, now with the agent's evidence in front of the analyst. Rejections need a reason (the API requires 1 to 500 characters), which is the training data for the next review.

**Controls.**
- Approvers are named. Northwind's ops tool passes the person's name as `decided_by` and keeps its own log, because Relay has one static key ([integration.md](integration.md)).
- Out-of-hours approvals are limited to Devon Park and a named deputy (open question from discovery).
- A rejected action kind is not proposed again for 30 minutes and a hold lifted early counts the same (ADR-0019 amendment 10), so the agent does not nag.
- The hold ceiling is the design's: at most 60 minutes, default 10, never both processors, and one open hold at a time.

**Measured.** Time for an analyst to understand an incident (S5, stopwatch from incident open to first correct statement), the approve and reject ratio and reasons, the time from detection to decision, and any approved action that an analyst later regretted.

**Go/no-go gate to stage 3:**

| Gate | Go if | No-go if |
|---|---|---|
| G6 usefulness | Median time to understand under 15 minutes (S5) on at least 3 real incidents | Median over 30 minutes, or fewer than 3 incidents seen (extend stage 2; do not skip) |
| G7 trust | At least 80% of approved actions judged correct in a review of every action | Any approved action that made an incident worse |
| G8 audit | Every executed action has `decided_by`, `decided_at` and the rationale visible (S6) | A missing approver |
| G9 owner | A written Northwind decision (Maya Ortiz, Aisha Rahman) to allow stage 3 | Silence is a no |

## Stage 3: allowlisted actions (proposal, not built)

**What would happen.** For a narrow subset of the allowlist, the agent would execute without waiting for a person, then tell a person. The candidates are the two with no side effect on routing: `triage_incident` and `resolve_incident` (the lifecycle only moves forward, [ADR-0019](../decisions/0019-phase-6-operations-agent.md) decision 3), and `redrive_payments` (the state-guarded worker never repeats a captured payment, ADR-0008). `hold_processor` stays approve-only because it changes where payments go.

**Why this is a proposal.** ADR-0019 decision 1 says an action with real effects runs only after a person approves it. Auto-execution needs an ADR amendment by the project owner, an allowlist setting per action kind defaulting to off, a test that proves it is off by default, and a change to this evaluation (the harness assumes an analyst approves). None of that exists, so stage 3 is not available to Northwind today and this document does not claim otherwise.

**Gate to enter** (would also apply): three clean weeks of stage 2 with G6 to G8 holding, and the amendment accepted.

## Rollback

| Trigger | Action | Time target (Simulated) |
|---|---|---|
| Any no-go at a gate, or a wrong action in any stage | Stop the `agent` service (`docker compose stop agent`). Recommendations stop; payments, routing and the console are unaffected, because the agent runs in its own container, never in the payment worker (ops-agent.md "Isolation") | 2 minutes |
| A hold is active and should not be | `POST /routing/holds/{id}/lift`; routing returns to the rules router on the next payment | 1 minute |
| The agent keeps proposing something unwanted | Reject it with a reason; it is not proposed again for 30 minutes | 1 minute |
| Wrong data fed in | Stop the feed at Northwind's side, keep Relay running, reconcile (Q10), and replay | 30 minutes |
| Decision to leave Relay entirely | Stop the agent, lift holds, stop the feed. Relay never wrote to Northwind's checkout in stages 1 and 2, so there is nothing to undo there. The static routing baseline (`ROUTING_STRATEGY=static`) ignores holds ([ADR-0009](../decisions/0009-phase-1-owner-decisions.md) decision 5) | 1 hour |

**Rollback drill (part of G5).** With a staged incident in the test environment: start the agent, approve one hold, then stop the agent and lift the hold, with a stopwatch. Record the time and who did it. Success is the 5-minute target in S7.

## Schedule (Simulated)

| Weeks | Stage | Exit |
|---|---|---|
| 1 to 3 | Shadow | G1 to G5 |
| 4 to 8 | Approve-only | G6 to G9 |
| 9 onward | Allowlisted actions, only if the amendment is accepted | Reviewed monthly |
