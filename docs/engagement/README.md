# Customer deployment engagement: Northwind Outfitters (Simulated)

**Everything in this folder is a mock engagement.** Northwind Outfitters is a fictional merchant, its people and numbers are invented, and every simulated item is labelled "Simulated". No real customer, payment or card data is involved. Numbers that are not labelled "Simulated" come from files in this repository, and each one names its file.

## The story in one page

**The customer.** Northwind Outfitters (Simulated) sells outdoor gear online and takes card payments through two processors: a primary and a backup. When the primary degrades, payments fail for an hour or more before anyone notices, and a payments analyst then spends hours working out what happened. Northwind asked for two things: faster detection with a plain-language reason, and a safe way to act on it.

**What was deployed.** Relay's AI operations agent (Phase 6, [ADR-0019](../decisions/0019-phase-6-operations-agent.md), [design](../architecture/ops-agent.md)). It opens a run for each incident, gathers evidence, classifies cause and severity, and recommends one action from a fixed list of four. A person approves or rejects the action. The local model drafts wording and a cause; the rules decide, and the rules answer is used whenever the two disagree.

**How the engagement ran**, in the order a forward-deployed engineer would do it:

1. [Discovery](discovery.md): who the stakeholders are, what hurts, the current numbers (Simulated), and the success criteria signed off before any build.
2. [Integration](integration.md): how Northwind's order and payment fields map to Relay's real API and events, and which data-quality checks run before the agent sees a record.
3. [Evaluation](evaluation.md): the agent scored on labelled cases that stand for Northwind's incident types, using the existing deepeval harness. It states what was run here and what was not.
4. [Rollout](rollout.md): shadow mode, then approve-only, then allowlisted actions, each behind a go/no-go gate with a rollback.
5. [Runbook](runbook.md): the handover for Northwind's ops team.

## What the evidence supports, and what it does not

- Supported by the repository: the agent detects injected outages and timeout storms, recommends only allowlisted actions, and never acts without approval. Scores come from 20 recorded synthetic runs ([agent-evaluation.md](../evaluation/agent-evaluation.md)).
- Stated limits, taken from that report: the rules call an injected outage `mixed` in one scenario (cause score 0.50 there), and the 2B local model's severity rarely matched the definition, so the rules answer is used (67% of classify steps in the REL-77 rerun). "The model drafts, the rules decide."
- Not built, so not claimed: a connector to a real processor (Relay's processors are simulated), an ingest path for a merchant's historical orders, and any automatic execution of actions. [Integration](integration.md) and [rollout](rollout.md) say exactly where these gaps sit and what closing each would take.
- Not run for this engagement: a fresh model run on Northwind-shaped data. That needs Docker, the host Ollama model and about two hours ([evaluation.md](evaluation.md) lists what ran).

## Why this is a forward-deployed case

It shows the parts of the job that are not code: turning a vague complaint into measurable success criteria, mapping a customer's data onto a product's real interfaces without pretending the product does more than it does, proving behaviour on labelled cases, and handing over with a rollback.
