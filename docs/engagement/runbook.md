# Runbook: Relay's operations agent, for Northwind's ops team

For the payments operations team at Northwind Outfitters (Simulated). Written at handover. Commands use Relay's real endpoints ([api-contract.md](../architecture/api-contract.md)); `BASE` is Relay's API address and `RELAY_API_KEY` the key, kept in the shell or your secrets store and never pasted into chat or tickets. Names and numbers about Northwind are Simulated.

```
BASE=http://127.0.0.1:8000        # use your Relay address; check the host port in docker-compose.yml
H="X-API-Key: $RELAY_API_KEY"
```

## What the agent does, in four lines

1. When Relay's router starts avoiding a processor, an incident opens and the agent starts one run for it.
2. It gathers evidence, works out cause and severity with fixed rules, asks the local model for its view, and uses the model's answer only when it agrees with the rules.
3. It recommends at most one action from four: `triage_incident`, `hold_processor`, `redrive_payments`, `resolve_incident`.
4. Nothing runs until a named person approves it. A recommendation expires after 30 minutes.

The recommendation text is the rules sentence. A paragraph labelled "The model's wording" is the model's, shown only when it contradicts no stored fact. When they differ, trust the rules sentence.

## Daily check (5 minutes)

| Check | Command or place | Healthy |
|---|---|---|
| Relay is up | `curl -s -H "$H" $BASE/health` | `{"status":"ok","database":"ok","redis":"ok"}` |
| Both processors report | `curl -s -H "$H" $BASE/processors/health` | Both listed, each with `attempts` above 0 over the day; states `preferred` or, briefly, `unknown` |
| Feed is fresh | Newest payment: `curl -s -H "$H" "$BASE/payments?limit=1"` | `created_at` within the last 10 minutes in trading hours (data-quality check Q8) |
| Reconciliation | Northwind's daily ledger report against Relay's captured totals per currency | Equal (Q10); a difference opens a ticket |
| Open incidents | `curl -s -H "$H" $BASE/incidents` | None, or each has a named owner |
| Open holds | `curl -s -H "$H" $BASE/routing/holds` | `active` is empty unless an incident is open |

## When an incident opens

1. **Read it.** Open the console's AI operations agent panel, or `curl -s -H "$H" "$BASE/agent/runs?status=waiting"` and then `curl -s -H "$H" $BASE/agent/runs/<run id>`. Each step shows what the agent saw, decided and why. A run in `running` is working; `waiting` means it needs you or is watching; `completed` and `failed` are final.
2. **Check the facts yourself.** Compare the failing processor with `GET /processors/health`. Is the error rate over the threshold (default 0.5)? Declines are never errors: a decline spike should not have opened an incident, so report one if it did.
3. **Decide on the pending action.** Use the table below. Approve with `POST $BASE/agent/runs/<run>/actions/<action>/approve`; reject with `POST .../reject` and a body `{"reason": "..."}`. Always record your name as `decided_by` in the approve body (`{"decided_by": "your name"}`); Relay has one shared key and does not know who you are.
4. **Tell people.** Post the incident id, the severity and the agreed action in Northwind's incident channel. Customer support (Lena Fischer's team) needs only the status and the processor.
5. **Switch checkout routing yourself if needed.** In stages 1 and 2 Relay does not touch Northwind's checkout. The agent's evidence supports your decision; the switch is still Northwind's own procedure.
6. **After recovery.** The agent proposes `resolve_incident` when recovery is recorded. Approve it only when you agree the incident is over. Lift any hold that is still active.

### Which action, and when to say no

| Action | What it does | Approve when | Reject when |
|---|---|---|---|
| `triage_incident` | Marks the incident as being worked | You have read the run | You are not the person who owns it |
| `hold_processor` | For 10 minutes (60 at most), new payments in Relay go to the other processor | The other processor is `preferred`, the incident is SEV1 or SEV2 and you agree the failing processor should rest | The other processor looks unhealthy to you, or the incident looks like a decline spike. Note that a held processor gets no traffic, so its recovery is not recorded until the hold ends or you lift it |
| `redrive_payments` | Re-drives the incident's linked payments that are `received` or retrying `failed`, now | You have confirmed the processor is working again | Payments are still failing. A captured payment is never repeated |
| `resolve_incident` | Closes the incident | Recovery is recorded and you agree | Failures continue |

A rejected action kind is not recommended again for 30 minutes. A hold you lift early counts the same.

### Severity in plain words

SEV1: no healthy processor remained, or 50 or more payments are linked. SEV3: fewer than 10 linked payments, recovery already recorded before the run, or a manual incident with no processor. SEV2: everything else (one processor failed while failover kept payments moving). These are fixed rules ([ADR-0019](../decisions/0019-phase-6-operations-agent.md) decision 4); the model does not set them.

## Known weaknesses (read once)

- When both processors fail at once, the rules may call the cause `mixed` for what was an outage (cause score 0.50 in that case, [evaluation.md](evaluation.md)). If the error list is all `outage` and `timeout`, treat it as an outage.
- The local model often gets severity wrong; the agent shows the rules answer. The model's wording is dropped when it contradicts a stored fact.
- A hold stops the traffic that would record recovery; do not leave a hold on after you know the processor is back.

## When something is wrong with the agent itself

| Symptom | Likely cause | Do this |
|---|---|---|
| No run for an open incident | The `agent` service is stopped or crashed | `docker compose ps`; `docker compose logs --tail 100 agent`; `docker compose up -d agent`. Unresolved incidents get a run on the first poll after restart |
| Run is `failed` | Three attempts ended without finishing | Read the final `note` step; work the incident by hand; report the run id |
| Steps say `model_unavailable` or `fallback_reason` is set | The local model is slow or down | Nothing: the rules answer is used and the run completes. Check Ollama if it persists. `AGENT_MODEL_TIMEOUT_SECONDS` (default 20) bounds each call |
| Approve returns 409 `action_expired` or `action_not_pending` | Older than 30 minutes, or no longer allowed, or already decided | Read the run again; the agent will propose a fresh action if one still applies |
| An incident is open but you believe nothing is wrong | A feed gap, or low traffic keeping the window thin | Check Q8 and Q9 in [integration.md](integration.md) before acting |
| Quarantine file keeps growing | Bad input from Northwind's export | Stop the feed; engineering owns the fix |

## Stop and rollback (any time, no approval needed)

1. `docker compose stop agent` stops recommendations; payments, routing and the console are not affected.
2. `curl -s -X POST -H "$H" $BASE/routing/holds/<hold id>/lift` ends an active hold.
3. Tell the incident channel, and record the time and reason in the ticket.

Restart with `docker compose up -d agent` after the cause is understood. Target for steps 1 and 2 together: under 5 minutes (S7), rehearsed in [rollout.md](rollout.md).

## Settings you may be asked about

| Setting | Default | Meaning |
|---|---|---|
| `HEALTH_WINDOW_SECONDS`, `HEALTH_MIN_ATTEMPTS`, `HEALTH_ERROR_THRESHOLD` | 60, 5, 0.5 | How the router decides a processor is `avoided` (`api/app/routing/config.py`); tune with Northwind's traffic before go-live |
| `AGENT_RECHECK_SECONDS` | 30 | How often a waiting run is re-checked |
| `AGENT_MODEL_TIMEOUT_SECONDS` | 20 | Longest wait for the model |
| `AGENT_RUN_RETENTION_DAYS` | 30 | Runs of resolved incidents are deleted this many days after they finish |
| `REDRIVE_AFTER_SECONDS` | 30 | A payment re-driven within this time is not re-driven again |

## Owners and contacts (Simulated)

| Role | Who | For |
|---|---|---|
| Day-to-day owner | Devon Park | Approvals, this runbook |
| Data feed and processor adapter | Tomas Weber | Feed gaps, Q1 to Q10 |
| Security and compliance | Aisha Rahman | Fields sent, allowlist changes, audit |
| Sponsor | Maya Ortiz | Gate decisions |
| Relay engineering (the deployment engineer) | Named at handover | Agent faults, model issues, evaluation reruns |

## Handover checklist

- [ ] The ops team has read this page and the "Known weaknesses" section.
- [ ] Two people have each run the stop-and-lift drill and recorded the time.
- [ ] Approver names are passed as `decided_by` and kept in Northwind's own log.
- [ ] Daily check and reconciliation have an owner and a time.
- [ ] The success criteria in [discovery.md](discovery.md) are on the team's wall, with the latest status.
- [ ] The next review date is set; at that review rerun the evaluation ([evaluation.md](evaluation.md), "To reproduce") on any new recorded runs.
