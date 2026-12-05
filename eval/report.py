"""Write docs/evaluation/agent-evaluation.md from the recorded runs (REL-74).

Run from the repository root inside the evaluation environment (see eval/README.md):

    python eval/report.py            # writes the report
    python eval/report.py --check    # exits 1 when the committed report is not the report of the recorded runs

Every figure is computed from `docs/evaluation/agent-eval/runs/*.json` with the deepeval metrics in `metrics.py`; the
output depends on nothing else (no clock, no network), so the same runs always give the same file. When
`docs/evaluation/agent-eval/runs-before-rel77/` exists (the REL-74 runs, before the REL-77 fixes) the report also sets
the two side by side. The hand-written
reading of the results lives in `docs/evaluation/agent-eval/reading.md` and is appended verbatim.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import metrics
import scoring

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "docs" / "evaluation" / "agent-eval" / "runs"
BEFORE_DIR = ROOT / "docs" / "evaluation" / "agent-eval" / "runs-before-rel77"
TRIAL_DIR = ROOT / "docs" / "evaluation" / "agent-eval" / "trial"
TRIAL_FILES = (
    ("before (REL-74): approve all, lift, no rejection", "outage-story__model__approve-all-after-outage.json"),
    ("after (REL-77): approve all, lift, no rejection", "lift-after-fix.json"),
)
REPORT = ROOT / "docs" / "evaluation" / "agent-evaluation.md"
FINDINGS = ROOT / "docs" / "evaluation" / "agent-eval" / "reading.md"
METRIC_KEYS = ("detection", "cause", "severity", "actions", "steps")
METRIC_TITLES = {
    "detection": "Detection",
    "cause": "Cause",
    "severity": "Severity",
    "actions": "Actions",
    "steps": "Steps",
}
CASE_METRICS = {
    "cause": metrics.CauseMetric,
    "severity": metrics.SeverityMetric,
    "actions": metrics.ActionMetric,
    "steps": metrics.StepCompletenessMetric,
}
STACK_TITLES = {"model": "model stack", "rules": "rules-only baseline"}


def mean(values: list[float | None]) -> float | None:
    real = [v for v in values if v is not None]
    return sum(real) / len(real) if real else None


def spread(values: list[float]) -> float:
    """The range (largest minus smallest) of one score over repeated runs."""
    return max(values) - min(values) if values else 0.0


def fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def pct(part: int, whole: int) -> str:
    return "n/a" if whole == 0 else f"{100 * part / whole:.0f}% ({part} of {whole})"


def findings_text() -> str:
    return FINDINGS.read_text(encoding="utf-8").strip() if FINDINGS.exists() else ""


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return lines + [""]


def score_record(record: dict[str, Any], label: dict[str, Any]) -> dict[str, Any]:
    """Score one recorded run with the deepeval metrics: detection for the file, four checks per expected incident."""
    detection = metrics.DetectionMetric()
    detection.measure(metrics.detection_case(record, label))
    cases = []
    for match in scoring.match_incidents(record, label):
        if match.run is None:
            continue
        case = metrics.incident_case(record, match)
        row: dict[str, Any] = {"processor": match.expected["processor"], "path": scoring.case_path(match)}
        row["reasons"] = {}
        for key, metric_class in CASE_METRICS.items():
            metric = metric_class()
            row[key] = metric.measure(case)
            row["reasons"][key] = metric.reason
        row["raw"] = scoring.raw_model_answers(match)
        cases.append(row)
    return {
        "detection": detection.score,
        "detection_reason": detection.reason,
        "cases": cases,
        "missed": [m.expected["processor"] for m in scoring.match_incidents(record, label) if m.run is None],
    }


def load(runs_dir: Path, labels: dict[str, Any]) -> list[dict[str, Any]]:
    order = list(labels["scenarios"])
    loaded = []
    for file in sorted(Path(runs_dir).glob("*.json")):
        record = scoring.read_record(file)
        scores = score_record(record, labels["scenarios"][record["scenario"]])
        loaded.append({"record": record, "scores": scores})
    loaded.sort(key=lambda r: (order.index(r["record"]["scenario"]), r["record"]["path"], r["record"]["repeat"]))
    return loaded


def run_value(item: dict[str, Any], key: str) -> float | None:
    """One run's score for a metric: detection, or the mean over its cases."""
    if key == "detection":
        return item["scores"]["detection"]
    return mean([c[key] for c in item["scores"]["cases"]])


def select(items: list[dict[str, Any]], scenario: str | None = None, path: str | None = None) -> list[dict[str, Any]]:
    return [
        i
        for i in items
        if (scenario is None or i["record"]["scenario"] == scenario) and (path is None or i["record"]["path"] == path)
    ]


def _scenarios(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    present = {i["record"]["scenario"] for i in items}
    return [s for s in labels["scenarios"] if s in present]


def headline(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    rows = []
    for scenario in _scenarios(items, labels):
        for path in ("model", "rules"):
            chosen = select(items, scenario, path)
            if not chosen:
                continue
            rows.append(
                [scenario, STACK_TITLES[path], str(len(chosen))]
                + [fmt(mean([run_value(i, k) for i in chosen])) for k in METRIC_KEYS]
            )
    return table(["Scenario", "Stack", "Runs"] + [METRIC_TITLES[k] for k in METRIC_KEYS], rows)


def by_path(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    rows = []
    for scenario in _scenarios(items, labels):
        for stack in ("model", "rules"):
            cases = [c for i in select(items, scenario, stack) for c in i["scores"]["cases"]]
            for used in ("model", "rules"):
                chosen = [c for c in cases if c["path"] == used]
                if not chosen:
                    continue
                label = "model answer used" if used == "model" else "rules answer used"
                rows.append(
                    [scenario, STACK_TITLES[stack], label, str(len(chosen))]
                    + [fmt(mean([c[k] for c in chosen])) for k in METRIC_KEYS[1:]]
                )
    return table(
        ["Scenario", "Stack", "Path of the first classify step", "Cases"] + [METRIC_TITLES[k] for k in METRIC_KEYS[1:]],
        rows,
    )


def fallback_section(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    rows = []
    total_steps = total_rules = 0
    for scenario in _scenarios(items, labels):
        chosen = select(items, scenario, "model")
        if not chosen:
            continue
        counts = [scoring.fallback_counts(i["record"]) for i in chosen]
        steps = sum(c["classify_steps"] for c in counts)
        rules = sum(c["rules_used"] for c in counts)
        reasons: dict[str, int] = {}
        for c in counts:
            for key, n in c["reasons"].items():
                reasons[key] = reasons.get(key, 0) + n
        cases = [c for i in chosen for c in i["scores"]["cases"]]
        first_rules = sum(1 for c in cases if c["path"] == "rules")
        total_steps += steps
        total_rules += rules
        rows.append(
            [
                scenario,
                str(steps),
                pct(rules, steps),
                pct(first_rules, len(cases)) if cases else "n/a",
                ", ".join(f"{k} {n}" for k, n in sorted(reasons.items())) or "none",
            ]
        )
    rows.append(["all scenarios", str(total_steps), pct(total_rules, total_steps), "", ""])
    return table(
        [
            "Scenario (model stack)",
            "Classify steps",
            "Rules answer used (all steps)",
            "Rules answer used (first step of each incident)",
            "Reasons (steps)",
        ],
        rows,
    )


def wording_section(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    rows = []
    attempted_all = dropped_all = 0
    for scenario in _scenarios(items, labels):
        chosen = select(items, scenario, "model")
        if not chosen:
            continue
        counts = [scoring.wording_counts(i["record"]) for i in chosen]
        attempted = sum(c["attempted"] for c in counts)
        dropped = sum(c["dropped"] for c in counts)
        attempted_all += attempted
        dropped_all += dropped
        rows.append([scenario, str(attempted), str(dropped), pct(dropped, attempted)])
    rows.append(["all scenarios", str(attempted_all), str(dropped_all), pct(dropped_all, attempted_all)])
    return table(
        [
            "Scenario (model stack)",
            "Evaluations where the wording was checked",
            "Dropped (`reasoning_contradiction`)",
            "Dropped rate",
        ],
        rows,
    )


def reproducibility(items: list[dict[str, Any]], labels: dict[str, Any]) -> tuple[list[str], dict[str, float]]:
    rows = []
    widest = dict.fromkeys((*METRIC_KEYS, "fallback"), 0.0)
    for scenario in _scenarios(items, labels):
        chosen = select(items, scenario, "model")
        if len(chosen) < 2:
            continue
        cells = []
        for key in (*METRIC_KEYS, "fallback"):
            if key == "fallback":
                values = [scoring.fallback_counts(i["record"]) for i in chosen]
                series: list[float | None] = [
                    v["rules_used"] / v["classify_steps"] if v["classify_steps"] else None for v in values
                ]
            else:
                series = [run_value(i, key) for i in chosen]
            real = [v for v in series if v is not None]
            if not real:
                cells.append("n/a")
                continue
            widest[key] = max(widest[key], spread(real))
            cells.append(f"{min(real):.2f} to {max(real):.2f}")
        rows.append([scenario, str(len(chosen))] + cells)
    header = ["Scenario", "Repeats"] + [METRIC_TITLES[k] for k in METRIC_KEYS] + ["Fallback rate"]
    return table(header, rows), widest


def raw_model_section(items: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    rows = []
    for scenario in _scenarios(items, labels):
        answers = [a for i in select(items, scenario) for c in i["scores"]["cases"] for a in c["raw"]]
        if not answers:
            continue
        cause = sum(1 for a in answers if a["cause"] == a["expected_cause"])
        severity = sum(1 for a in answers if a["severity"] == a["expected_severity"])
        rows.append([scenario, str(len(answers)), pct(cause, len(answers)), pct(severity, len(answers))])
    return table(
        ["Scenario", "Model answers", "Cause matches the injected fault", "Severity matches the definition"], rows
    )


def context_section(items: list[dict[str, Any]]) -> list[str]:
    rows = []
    for i in items:
        r = i["record"]
        incidents = r["incidents"]
        runs = r["agent_runs"]
        analyst = r["analyst"]
        rows.append(
            [
                r["scenario"],
                f"{r['path']} {r['repeat']}",
                str(len(incidents)),
                str(sum(1 for x in incidents if x.get("recovered_at"))),
                str(sum(1 for x in incidents if x.get("status") == "resolved")),
                ", ".join(sorted({x["status"] for x in runs})) or "none",
                str(sum(len(x["actions"]) for x in runs)),
                f"{analyst['approved']} / {analyst['holds_lifted']}",
                str(analyst["stopped"]),
            ]
        )
    return table(
        [
            "Scenario",
            "Run",
            "Incidents",
            "Recovery recorded",
            "Resolved",
            "Agent run status",
            "Actions proposed",
            "Approved / holds lifted",
            "Analyst stopped because",
        ],
        rows,
    )


def wrong_section(items: list[dict[str, Any]]) -> list[str]:
    found: dict[tuple[str, str, str, str], int] = {}
    for i in items:
        r = i["record"]
        stack = STACK_TITLES[r["path"]]
        if i["scores"]["detection"] < 1.0:
            key = (r["scenario"], stack, "Detection", i["scores"]["detection_reason"])
            found[key] = found.get(key, 0) + 1
        for case in i["scores"]["cases"]:
            for metric in ("cause", "severity", "actions", "steps"):
                if case[metric] < 1.0:
                    key = (
                        r["scenario"],
                        stack,
                        METRIC_TITLES[metric],
                        f"processor {case['processor']}: {case['reasons'][metric]}",
                    )
                    found[key] = found.get(key, 0) + 1
    if not found:
        return ["No check failed in any recorded run.", ""]
    rows = [[s, st, m, reason.replace("|", "/"), str(n)] for (s, st, m, reason), n in sorted(found.items())]
    return table(["Scenario", "Stack", "Check", "What the agent did", "Runs"], rows)


def arrow(before: str, after: str) -> str:
    return before if before == after else f"{before} -> {after}"


def _rate(part: int, whole: int) -> str:
    return pct(part, whole) if whole else "n/a"


def _first_step_counts(items: list[dict[str, Any]], scenario: str) -> tuple[int, int]:
    """(cases, cases whose first classify step kept the model's answer) in the model stack."""
    cases = [c for i in select(items, scenario, "model") for c in i["scores"]["cases"]]
    return len(cases), sum(1 for c in cases if c["path"] == "model")


def _fallbacks(items: list[dict[str, Any]], scenario: str) -> tuple[int, int, dict[str, int]]:
    steps = rules = 0
    reasons: dict[str, int] = {}
    for i in select(items, scenario, "model"):
        counts = scoring.fallback_counts(i["record"])
        steps += counts["classify_steps"]
        rules += counts["rules_used"]
        for key, n in counts["reasons"].items():
            reasons[key] = reasons.get(key, 0) + n
    return steps, rules, reasons


def _wording(items: list[dict[str, Any]], scenario: str) -> tuple[int, int]:
    counts = [scoring.wording_counts(i["record"]) for i in select(items, scenario, "model")]
    return sum(c["attempted"] for c in counts), sum(c["dropped"] for c in counts)


def _totals(items: list[dict[str, Any]], scenario: str, path: str) -> tuple[int, int]:
    """(agent steps, actions proposed) recorded for one scenario and stack."""
    runs = [r for i in select(items, scenario, path) for r in i["record"]["agent_runs"]]
    return sum(len(r["steps"]) for r in runs), sum(len(r["actions"]) for r in runs)


def comparison_section(before: list[dict[str, Any]], after: list[dict[str, Any]], labels: dict[str, Any]) -> list[str]:
    """After beside before (REL-77), per scenario and path; the same scenarios, seed, repeats and scripted analyst."""
    score_rows, path_rows, fallback_rows, wording_rows, size_rows = [], [], [], [], []
    for scenario in _scenarios(before + after, labels):
        for path in ("model", "rules"):
            b, a = select(before, scenario, path), select(after, scenario, path)
            if not (b and a):
                continue
            score_rows.append(
                [scenario, STACK_TITLES[path], f"{len(b)} / {len(a)}"]
                + [
                    arrow(fmt(mean([run_value(i, k) for i in b])), fmt(mean([run_value(i, k) for i in a])))
                    for k in METRIC_KEYS
                ]
            )
            (bsteps, bactions), (asteps, aactions) = _totals(before, scenario, path), _totals(after, scenario, path)
            size_rows.append(
                [
                    scenario,
                    STACK_TITLES[path],
                    arrow(str(bsteps), str(asteps)),
                    arrow(str(bactions), str(aactions)),
                ]
            )
        (bn, bm), (an, am) = _first_step_counts(before, scenario), _first_step_counts(after, scenario)
        if bn or an:
            path_rows.append([scenario, f"{bn} / {an}", arrow(_rate(bm, bn), _rate(am, an))])
        (bs, br, breasons), (as_, ar, areasons) = _fallbacks(before, scenario), _fallbacks(after, scenario)
        if bs or as_:
            names = sorted(set(breasons) | set(areasons))
            fallback_rows.append(
                [
                    scenario,
                    f"{bs} / {as_}",
                    arrow(_rate(br, bs), _rate(ar, as_)),
                    ", ".join(f"{k} {breasons.get(k, 0)} -> {areasons.get(k, 0)}" for k in names) or "none",
                ]
            )
        (bw, bd), (aw, ad) = _wording(before, scenario), _wording(after, scenario)
        if bw or aw:
            wording_rows.append([scenario, f"{bw} / {aw}", f"{bd} / {ad}", arrow(_rate(bd, bw), _rate(ad, aw))])
    return [
        "Each cell reads *before (REL-74) -> after (REL-77)*; one value means it did not change. Same scenarios, "
        "seed 74, repeats and scripted analyst; the differences are the lift rule and the model's prompt. A pair of "
        "counts is before / after.",
        "",
        "### Scores",
        "",
        *table(["Scenario", "Stack", "Runs"] + [METRIC_TITLES[k] for k in METRIC_KEYS], score_rows),
        "### Path of the first classify step (model stack)",
        "",
        *table(["Scenario", "Incidents", "Model answer used"], path_rows),
        "### Fallback rate (model stack, every classify step)",
        "",
        *table(["Scenario", "Classify steps", "Rules answer used", "Reasons (steps)"], fallback_rows),
        "### Model wording dropped by the fact check (model stack)",
        "",
        *table(["Scenario", "Wording checked", "Dropped", "Dropped rate"], wording_rows),
        "### Agent steps and actions recorded",
        "",
        *table(["Scenario", "Stack", "Steps", "Actions proposed"], size_rows),
    ]


def trial_section(trials_dir: Path) -> list[str]:
    """The REL-74 trial (a lifted hold re-proposed) beside the same trial on the REL-77 code."""
    rows = []
    for label, name in TRIAL_FILES:
        file = Path(trials_dir) / name
        if not file.exists():
            continue
        trial = json.loads(file.read_text(encoding="utf-8"))
        kinds = trial["action_kinds"]
        after_lift = trial.get("hold_proposals_after_lift")
        run = trial["run"]
        status = run["status"] if isinstance(run, dict) else ", ".join(r["status"] for r in run)
        rows.append(
            [
                label,
                str(kinds.get("hold_processor", 0)),
                "not recorded" if after_lift is None else str(after_lift),
                str(sum(kinds.values())),
                str(trial["step_count"]),
                status,
            ]
        )
    if len(rows) < 2:
        return []
    return table(
        [
            "Trial (outage-story, model)",
            "hold_processor proposed",
            "Proposed after the first lift",
            "Actions",
            "Steps",
            "Run status",
        ],
        rows,
    )


METHOD = """\
All data in this report is synthetic: seeded scenarios run against the simulated processors, one fresh stack per run
(`docker compose down -v`, then `up -d --wait`). Nothing here comes from a real merchant.

- **Scenarios** (`simulator/generator/scenarios.py`, seed 74, 4 payments a second): `outage-story` (Processor A down
  for payments 25 to 64), `both-outage` (A down for 25 to 64 and B for 35 to 55, so no healthy processor remains for a
  while), `timeout-storm` (A times out on 60% of payments 25 to 84), `decline-spike` (A declines 80% of payments 25
  to 64: declines are not errors, so no incident is expected) and `quiet` (no fault).
- **Labels** (`eval/scenarios.json`) come from the injected fault, never from Relay's own rules: the incident
  expected, the processor, the cause (`outage` or `timeouts`), and the action rules. The expected severity is the
  ADR-0019 decision 4 definition evaluated on the facts the run stored.
- **Two stacks.** The *model stack* uses the host Ollama model (`granite3.3:2b`), 3 repeats per scenario. The
  *rules-only baseline* starts the same stack with `OLLAMA_URL=http://127.0.0.1:9`, so the model is unreachable and
  every answer comes from the rules; the rules are deterministic, so it runs once per scenario.
- **The analyst** is a script that approves every pending recommendation the way the console would, until every
  incident's run is final, a run stops changing for 90 seconds, or 7 minutes pass after the load ends. After the
  fault has ended it also lifts any active hold and rejects any further `hold_processor` proposal (a person would
  release a hold once the outage is over; an approved hold otherwise keeps the recovered processor from receiving the
  traffic that records its recovery).
- **Checks** (deepeval 4.3.4, development-only, deterministic, no AI judge, `eval/metrics.py`): *detection* (an
  incident opened for the injected fault and none for a decline spike or a quiet run); *cause* (the agent's cause equals
  the fault's); *severity* (the agent's severity equals the definition on the stored facts); *actions* (the share of
  the applicable action rules that hold: the first action is `triage_incident`; every action is on the allowlist; a
  `hold_processor` is proposed once triaged when no recovery is recorded, the other processor is preferred, no hold is
  active and severity is SEV1 or SEV2; no hold is proposed while the other processor is not preferred; a
  `resolve_incident` is proposed when the incident recorded its recovery); *steps* (each evaluation has detect, gather,
  classify and recommend in order, each with a rationale and a source). Cause and severity score the first evaluation of
  each incident, which is what an analyst sees when it opens.
- **Paths.** A case is on the *model answer used* path when the first classify step kept the model's answer and on the
  *rules answer used* path when the rules answer replaced it (`fallback_reason` says why). The fallback rate counts every
  classify step.
- **Wording.** ADR-0019 decision 8: the model's wording is dropped when it contradicts a stored fact
  (`reasoning_contradiction`). The table counts the classify steps where the wording was checked (the model's answer
  matched the rules) and how many were dropped.
- **Tolerance.** The 3 model repeats use the same seed, so the load is identical and what varies is the model's answers
  and the timing; the tolerance below is the widest range of a score over the repeats."""


def build_report(
    runs_dir: Path,
    labels: dict[str, Any],
    findings: str,
    before_dir: Path | None = None,
    trials_dir: Path | None = None,
) -> str:
    items = load(runs_dir, labels)
    before = load(before_dir, labels) if before_dir is not None and Path(before_dir).is_dir() else []
    repro_table, widest = reproducibility(items, labels)
    tolerance = ", ".join(f"{METRIC_TITLES.get(k, 'Fallback rate').lower()} {w:.2f}" for k, w in widest.items())
    lines = [
        "# Agent evaluation",
        "",
        "Phase 6, REL-74 and REL-77. How well the operations agent (ADR-0019, `docs/architecture/ops-agent.md`) detects, classifies and "
        "recommends on labelled, seeded incidents, with deterministic checks and no AI judge. All data is synthetic. "
        f"{len(items)} recorded runs; generated by `eval/report.py` from `docs/evaluation/agent-eval/runs/`, do not edit.",
        "",
        "## Method",
        "",
        METHOD,
        "",
        "## Results per scenario",
        "",
        "Mean score per run, 0 to 1 (1 is every check passing). Cause, severity, actions and steps are scored per expected "
        "incident; `n/a` where the scenario expects no incident. **Rules-only baseline** rows are the same scenarios with "
        "the model unreachable.",
        "",
        *headline(items, labels),
        "## Results per path",
        "",
        "Split by which answer the first classify step used: the model's, or the rules' after a fallback.",
        "",
        *by_path(items, labels),
        "## Fallback rate",
        "",
        "How often the rules answer replaced the model's in the model stack, and why (ADR-0013, ADR-0019 decision 2).",
        "",
        *fallback_section(items, labels),
        "## Model wording dropped by the fact check",
        "",
        "How often the model's wording was dropped by the fact check (ADR-0019 decision 8), per scenario, in the model stack. "
        "The check applies only when the model's cause and severity matched the rules, so an evaluation that fell back for "
        "another reason is not counted here (see the fallback table).",
        "",
        *wording_section(items, labels),
        "## Reproducibility and tolerance",
        "",
        "Lowest to highest score over the repeated seeded model runs of each scenario.",
        "",
        *repro_table,
        f"**Stated tolerance:** over the repeated seeded model runs, a score differed by at most the following range "
        f"(highest minus lowest): {tolerance}. A change in a result inside this range is not evidence of a change in the agent.",
        "",
        "## The model's raw answers against the injected fault",
        "",
        "Every model answer in a classify step, whether kept or replaced by the rules, against the fault and the definition.",
        "",
        *raw_model_section(items, labels),
        "## Each recorded run",
        "",
        *context_section(items),
        "## Where the agent is wrong",
        "",
        "Every check that scored below 1 in a recorded run, with what the agent did.",
        "",
        *wrong_section(items),
    ]
    if before:
        lines += [
            "## Before and after the REL-77 fixes",
            "",
            "REL-77 made two changes to the agent: a hold a person lifts is not proposed again for 30 minutes (it counts "
            "like a rejection), and the model's prompt states the ADR-0019 severity rules and the cause rules with the "
            f"run's numbers. The {len(before)} REL-74 runs (`docs/evaluation/agent-eval/runs-before-rel77/`) are the "
            f"*before* set; the {len(items)} runs above are the *after* set. The cross-check, the fact check, routing "
            "and the scripted analyst did not change.",
            "",
            *comparison_section(before, items, labels),
        ]
        trial = trial_section(trials_dir) if trials_dir is not None else []
        if trial:
            lines += [
                "### The lifted-hold trial",
                "",
                "One `outage-story` model run with an analyst that approves everything and lifts the hold once the "
                "outage is over, and never rejects a later hold. Not one of the recorded runs.",
                "",
                *trial,
            ]
    if findings:
        lines += ["## Findings", "", findings, ""]
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write docs/evaluation/agent-evaluation.md from the recorded runs")
    parser.add_argument("--check", action="store_true", help="exit 1 when the committed report is out of date")
    args = parser.parse_args(argv)
    labels = scoring.load_labels(Path(__file__).resolve().parent / "scenarios.json")
    text = build_report(RUNS_DIR, labels, findings_text(), BEFORE_DIR, TRIAL_DIR)
    if args.check:
        current = REPORT.read_text(encoding="utf-8") if REPORT.exists() else ""
        print(
            "REPORT=PASS"
            if current == text
            else "REPORT=FAIL the committed report is not the report of the recorded runs"
        )
        return 0 if current == text else 1
    with REPORT.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    print(f"wrote {REPORT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
