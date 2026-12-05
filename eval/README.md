# Agent evaluation (REL-74)

Scores the operations agent (ADR-0019) on labelled, seeded incidents with deterministic checks. No AI judge, no
network, no API key in the scorer. All data is synthetic. Results: [`docs/evaluation/agent-evaluation.md`](../docs/evaluation/agent-evaluation.md).

| File | Holds |
| --- | --- |
| `scenarios.json` | The labels: expected incidents, causes and action rules, taken from the injected fault |
| `scoring.py` | The checks, as plain functions on a recorded run |
| `metrics.py` | The deepeval metrics (subclasses of `BaseMetric`) that call them |
| `test_agent_eval.py`, `test_harness.py` | Tests of the checks, the harness and the report, and the committed runs |
| `report.py` | Writes `docs/evaluation/agent-evaluation.md` from the recorded runs |
| `requirements.txt` | `deepeval==4.3.4` and its pytest; development-only, never in the api image |

## Setup (once, from the repository root)

```
ollama pull granite3.3:2b
python -m venv eval/.venv
eval/.venv/Scripts/pip install -r eval/requirements.txt      # Linux and macOS: eval/.venv/bin/pip
```

## Run the evaluation (needs Docker and the host Ollama)

```
export RELAY_API_KEY=any-local-value        # PowerShell: $env:RELAY_API_KEY = "any-local-value"
python scripts/agent_eval.py --max-minutes 100
```

The script uses only the standard library. It runs 20 seeded runs, one after another, each on a fresh stack
(`docker compose down -v`, then `up -d --wait`): per scenario 3 repeats with the host model and 1 with the model
unreachable (the rules-only baseline). Each run is recorded under `docs/evaluation/agent-eval/runs/`. A run already
recorded is skipped, so when the command stops at its time budget (`3` exit code), run it again to continue; one run
takes about 3 to 8 minutes, the whole set about 2 hours. Use `--only <scenario>` for one scenario and `--dry-run` to see
what is left. It restarts the stack for every run, so do not run it beside work that needs the stack. Stop the stack
afterwards with `docker compose down -v`.

## Score and report (no Docker, no model)

```
export DEEPEVAL_TELEMETRY_OPT_OUT=1         # the tests set it too; set it for report.py as well
eval/.venv/Scripts/python -m pytest eval
eval/.venv/Scripts/python eval/report.py            # rewrites docs/evaluation/agent-evaluation.md
eval/.venv/Scripts/python eval/report.py --check    # exits 1 when the committed report is out of date
```

CI runs the same two commands in the `agent-eval` job (10-minute limit; about 1 minute per run) on the committed runs
only, and the dependency audit covers `eval/requirements.txt`. The hand-written reading of the results is
`docs/evaluation/agent-eval/reading.md`, which the report appends.
