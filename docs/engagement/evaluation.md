# Evaluation: the agent on Northwind's labelled cases

Northwind Outfitters is **Simulated**. This page reuses Relay's existing agent evaluation ([docs/evaluation/agent-evaluation.md](../evaluation/agent-evaluation.md), harness in [`eval/`](../../eval/README.md)) and states exactly what was run for this engagement and what was not. No result below was invented; every score is read from the committed report.

## What was run, and what was not

| Item | Status | Detail |
|---|---|---|
| Scoring of the 20 committed recorded runs with the deepeval harness (`python -m pytest eval`) | **Run 2026-12-04** | `112 passed`; deepeval 4.3.4, Python 3.12.10, no Docker, no model, no network in the scorer; telemetry off (`DEEPEVAL_TELEMETRY_OPT_OUT=1`) |
| Check that the committed report matches the recorded runs (`python eval/report.py --check`) | **Run 2026-12-04** | `REPORT=PASS` |
| A fresh model run on Northwind-shaped data (`python scripts/agent_eval.py`) | **Not run** | Needs Docker, the host Ollama model `granite3.3:2b`, a fresh stack for each of 20 runs, about 2 hours ([eval/README.md](../../eval/README.md)). The runs scored here were recorded by REL-77 |
| Any run on real Northwind data | **Not possible** | Northwind is fictional |

The commands were run in a clean virtual environment outside the repository from the `rel-79-engagement` worktree; nothing was installed into the repository.

**What "Northwind's labelled cases" means.** There are no new recordings. Each of the five seeded scenarios in `eval/scenarios.json` (labels taken from the fault injected into the simulator, never from Relay's own rules) is paired with the Northwind situation it stands for. The pairing is Simulated; the scores are the repository's.

| Northwind case (Simulated) | Stands in for scenario | Label (from `eval/scenarios.json`) |
|---|---|---|
| N1: primary acquirer down for about an hour | `outage-story` | Incident expected on A, cause `outage` |
| N2: both acquirers fail, overlapping | `both-outage` | Incidents on A and B, cause `outage`; no healthy processor remains for a while |
| N3: primary acquirer times out on most payments | `timeout-storm` | Incident on A, cause `timeouts` |
| N4: issuer decline spike (the bank says no, the processor is fine) | `decline-spike` | No incident expected |
| N5: an ordinary day | `quiet` | No incident expected |

## Results

From [agent-evaluation.md](../evaluation/agent-evaluation.md), "Results per scenario" (REL-77 after set). Seed 74, 3 model repeats and 1 rules-only run per scenario, all synthetic. Scores run 0 to 1; `n/a` where no incident is expected.

| Northwind case | Stack | Detection | Cause | Severity | Actions | Steps |
|---|---|---|---|---|---|---|
| N1 (outage-story) | model | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| N1 | rules only | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| N2 (both-outage) | model | 1.00 | **0.50** | 1.00 | 1.00 | 1.00 |
| N2 | rules only | 1.00 | **0.50** | 1.00 | 1.00 | 1.00 |
| N3 (timeout-storm) | model | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| N3 | rules only | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 |
| N4 (decline-spike) | model | 1.00 | n/a | n/a | n/a | n/a |
| N5 (quiet) | model | 1.00 | n/a | n/a | n/a | n/a |

The five checks are deterministic Python functions in `eval/scoring.py`, wrapped as deepeval metrics in `eval/metrics.py`: detection, cause, severity (against the ADR-0019 decision 4 definition on the stored facts), actions (allowlist and the action rules in `eval/scenarios.json`) and steps (detect, gather, classify, recommend, each with a rationale and a source). There is no AI judge.

## Against Northwind's success criteria

| Criterion ([discovery.md](discovery.md)) | What the repository evidence says | Verdict |
|---|---|---|
| S1 detection | An incident opened for every injected outage and timeout storm, including both processors in `both-outage` (detection 1.00 in all) | Met on the five synthetic cases; unproven on Northwind data |
| S2 no false alarm | No incident in the 8 `decline-spike` and `quiet` runs (detection 1.00) | Met on synthetic cases |
| S3 cause right in 9 of 10 | Cause is 1.00 in N1 and N3 but **0.50 in N2**: the rules called Processor A `mixed` in all 4 runs because a timeout and a capture failure appeared among about 30 outage failures, while the label is `outage` | **Not met on N2**; the source of the error is the rules, not the model. A fix needs a change to the cause rule and an ADR amendment, and was not made here |
| S4 only allowed actions | The allowlist check held in all 16 agent runs of the 12 incident recordings (REL-74 reading, carried through REL-77) | Met on synthetic cases |
| S5 under 15 minutes to understand | Not measured. The harness scores correctness, not analyst time | **Not evaluated**; measured in approve-only mode ([rollout.md](rollout.md)) |
| S6 named approver | Not part of the harness; `decided_by` is a label ([integration.md](integration.md)) | Needs Northwind's console to pass the approver; verified at the go/no-go gate |
| S7 rollback in 5 minutes | Not part of the harness | Rehearsed at stage 1 ([rollout.md](rollout.md)) |

## What the model adds, and what it does not

The report's findings, repeated here because a customer should hear them plainly:

- The model stack and the rules-only baseline score the same on cause, severity and steps, because the rules answer is what is stored. Across the model stack the rules answer replaced the model's in 67% of classify steps (39 of 58).
- In N1 the model's severity matched the definition in 0 of 15 answers, so the rules answer was used in 15 of 15 steps. In N3 it matched in 14 of 16.
- The model's wording was dropped by the fact check in 3 of 13 checked cases in N3 (23%).
- Fallback rate varies between runs (0.33 to 0.40 in N3 over three repeats), so it is quoted as a range. The tolerance for the scores is 0.00 over three repeats; the sample is small and the runs are short (10 to 15 seconds of load per fault at 4 payments a second).

So the claim for Northwind is "the rules detect and recommend; the model drafts wording, labelled as the model's", the same limit the owner accepted in the Phase 6 exit review (`docs/evaluation/phase-6-exit-review.md`).

## Limits specific to this engagement

- The cases are stand-ins, and the runs load Relay at 4 payments a second. Northwind's average is about 0.016 a second (42,000 a month, Simulated), roughly one payment a minute, so with the defaults (60 second window, at least 5 attempts, `api/app/routing/config.py`) a processor would often stay `unknown` off-peak. The health window and minimum attempts must be tuned to Northwind's traffic before go-live (Q9 in [integration.md](integration.md)); nothing here shows how the agent behaves at that rate.
- The evaluation runs on Relay's simulated processors. It says nothing about real acquirers' error shapes.
- The scripted analyst approves every recommendation and lifts holds after the fault. Human behaviour in approve-only mode is exactly what the rollout measures.

## To reproduce

```
python -m venv eval/.venv
eval/.venv/Scripts/pip install -r eval/requirements.txt        # Linux and macOS: eval/.venv/bin/pip
export DEEPEVAL_TELEMETRY_OPT_OUT=1                            # PowerShell: $env:DEEPEVAL_TELEMETRY_OPT_OUT = "1"
eval/.venv/Scripts/python -m pytest eval
eval/.venv/Scripts/python eval/report.py --check
```

To record new runs (Docker and Ollama needed): `python scripts/agent_eval.py --max-minutes 100`, then the two commands above.
