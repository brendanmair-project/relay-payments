# ADR-0020: A "protected by failover" figure in the Money saved headline

Template: claude/decision@1

Status: Accepted  
Decision owner: Brendan  
Date: 2026-11-16  
Supersedes: None (adds to the REL-64 money-saved definitions in `docs/product/metrics.md`)  
Superseded by: None

## Context and forces

The Money saved headline (REL-64) counts a payment as rescued only when it failed an attempt and was captured on a later one. Failover works earlier than that: while a processor is avoided (or held, ADR-0019), Relay sends new payments straight to the healthy processor, so they never fail. They are therefore never counted, and the headline read "28 rescued: 0 by failover, 28 by retry", which looks as if failover did nothing.

- Audience: a hiring manager reading the first screen must see what failover achieved, without an inflated number.
- Constraints: every figure is measured from stored data and labelled (ADR-0018 decision 5); no double counting with "rescued"; money is per currency and never summed across currencies (REL-64).
- Evidence: in the seeded outage story the router records each payment's routed reason (`failover`, `held`, `initial`, `retry`, `static`, `adaptive`) on its `payment.routed` events.

## Decision

Owner decisions recorded on 2026-11-16 (REL-73):

1. **Definition.** A payment is *protected by failover* when its first `payment.routed` event (attempt 1) sent it to a processor with reason `failover` or `held`, and it was captured on that first attempt (a payment whose first attempt failed and a retry then captured is "rescued" instead, decision 3). The figure reports their count and their captured amount in minor units per currency, over the same window as the rest of `money_saved`.
2. **Label.** It is an estimate, labelled "estimated: without failover these payments would have gone to the failing processor". It is not measured against a paired static run; the paired comparison stays in "Before and after" (ADR-0009, REL-30).
3. **No double counting.** A protected payment was captured on its first attempt, so it can never be "rescued" (which needs a failed attempt). A test proves the two sets are disjoint.
4. **The rescued line drops the split.** The console shows "N rescued" (captured after a failed attempt) without "0 by failover"; the API keeps `by_rescue_path` unchanged, so no response shape breaks.
5. **Reproducibility.** On the seeded outage story (seed 66) the count is reported with its spread over three runs as the tolerance, as for the other REL-64 figures.

## Alternatives considered

| Option | Benefits | Costs and risks | Decision |
|---|---|---|---|
| Count every payment sent away, captured or not | Larger number | Includes payments the healthy processor declined, which nothing protected | Rejected by the owner |
| Count only, no revenue | Safest claim | Weaker headline; the money is what the merchant cares about | Rejected by the owner |
| Keep "0 by failover" beside the new figure | No console change | Still reads as failover doing nothing | Rejected by the owner |

## Consequences

Positive:

- The first screen shows what failover achieved, separately from retry rescues, with an honest estimate label.

Negative and tradeoffs:

- The figure is an estimate: it assumes each protected payment would have failed on the avoided processor. During a partial degradation some would have succeeded there, so it can overstate; the label says it is an estimate.

Operational impact:

- One more field in `money_saved` (`protected_by_failover`), computed in the same query window; no migration.

## Validation and review

- Validate with: REL-73 tests on recorded events (definition, disjointness, per-currency amounts, empty window) and the reproducibility spread on three seeded story runs.
- Revisit when: a partial-degradation scenario shows a large overstatement, or a third processor is added.
- Owner: Brendan.
