# Discovery: Northwind Outfitters

All of Northwind Outfitters is **Simulated**: the company, the people, the numbers and the incident history are invented for this case. Relay facts cite their file.

## The merchant (Simulated)

Northwind Outfitters sells hiking, camping and climbing gear online in the United States, the euro area and the United Kingdom. It accepts cards in USD, EUR and GBP, three of the four currencies Relay supports ([ADR-0009](../decisions/0009-phase-1-owner-decisions.md)). It routes card payments through two processors, called here the primary acquirer (mapped to Relay's Processor A) and the backup acquirer (Processor B). Failover today is manual: someone edits a routing setting in Northwind's checkout after an analyst confirms a problem.

## Stakeholders (Simulated)

| Role | Name | What they care about | Part in the engagement |
|---|---|---|---|
| Head of Ecommerce, sponsor | Maya Ortiz | Revenue lost on bad payment days; one number for the board | Signs the success criteria and the go/no-go gates |
| Payments operations lead, day-to-day owner | Devon Park | Fewer hours spent reconstructing incidents; trusting what the tool says | Approves or rejects agent actions; owns the runbook |
| Payments analyst (two people) | Sam and Priya | A timeline per payment, a reason they can repeat to the processor | Daily users; labelled the incident history |
| Engineering lead | Tomas Weber | No new write path into checkout; small, reviewable integration | Owns the data feed and the processor adapter |
| Security and compliance | Aisha Rahman | No card data, no customer names in a third system; an audit trail | Reviews the data fields sent and the action allowlist |
| Customer support lead | Lena Fischer | Knowing within minutes whether "my payment failed" is a known incident | Receives incident status; no access to actions |

## Pain points (Simulated, in the words of the interviews)

1. "We find out from customers, not from a dashboard." Failures on the primary are noticed late.
2. "Working out why takes an afternoon." An analyst joins checkout logs, processor reports and support tickets by hand.
3. "Failover is a person with a text file." Switching is slow and nobody is sure when it is safe to switch back.
4. "We cannot tell a decline spike from an outage." Declines are normal processor behaviour; Relay's health counts only errors, never declines ([api-contract.md](../architecture/api-contract.md), `GET /processors/health`).
5. "We will not let software change routing on its own yet." This is the constraint that shapes the rollout.

## Current metrics (Simulated baseline, last 90 days)

| Measure | Value (Simulated) | How it was measured |
|---|---|---|
| Card payments per month | 42,000 | Northwind order export |
| Average order value | US$82 | Same export |
| Share of payments lost to processor-side failures (not declines) | 0.6% | Payments with an error status, per month |
| Estimated monthly revenue at risk from those failures | US$20,664 | 42,000 x 0.6% = 252 payments, times US$82 |
| Processor incidents in the 90 days | 5 | Support and ops tickets |
| Median time from start of incident to someone noticing | 34 minutes | Ticket timestamps against processor error logs |
| Median analyst time to explain one incident | 3.5 hours | Interviews with Sam and Priya |
| Time to fail over by hand | 25 minutes after the incident is confirmed | Interviews |

Relay's own comparison point is the 2-hour manual baseline, an assumption recorded in [ADR-0009](../decisions/0009-phase-1-owner-decisions.md) (decision 4) and risk R10, and the README says so. Northwind's Simulated 3.5 hours is its own figure and is not Relay evidence.

## Success criteria agreed up front (Simulated targets)

These were written and signed before the build. They are targets, not results.

| # | Criterion | Target (Simulated) | How it is checked |
|---|---|---|---|
| S1 | Detection: an incident is opened for each real processor degradation | Every labelled incident in the shadow period | Compare the agent's incidents with the analysts' own list |
| S2 | No false alarm from a decline spike or a normal day | Zero incidents opened on labelled decline-spike and quiet days | Same comparison |
| S3 | Cause is right | Matches the analysts' label on at least 9 of 10 labelled incidents | Analyst label against the stored cause |
| S4 | Only allowed actions are ever proposed | 100%, no exceptions | Allowlist check on every action ([evaluation](evaluation.md) check "allowlist") |
| S5 | Time for an analyst to understand an incident | Under 15 minutes, from 3.5 hours | Analyst timing in approve-only mode |
| S6 | Nothing changes without a named person | 100% of executed actions have `decided_by` and `decided_at` | Query of agent actions |
| S7 | Rollback | Agent stopped and holds lifted in under 5 minutes, rehearsed once | Rehearsal in [rollout.md](rollout.md) |

## Out of scope for this engagement

Real card data; any change to Northwind's checkout code; automatic execution of actions without approval (a later decision, see [rollout.md](rollout.md)); processors other than Northwind's two; currencies beyond USD, EUR and GBP.

## Open questions taken into integration

- Which fields does Northwind's export hold, and which of them may leave Northwind (see [integration.md](integration.md))?
- Who at Northwind is allowed to approve an action out of hours?
