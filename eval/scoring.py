"""Deterministic checks of the operations agent's recorded runs (REL-74, ADR-0019 decision 6).

Plain Python on the run records `scripts/agent_eval.py` writes: no model, no network, no judge. The expected answers
come from `eval/scenarios.json`, which is labelled from the fault injected into the simulator, never from Relay's own
rules. The deepeval metrics in `metrics.py` wrap these functions.

A record is scored per expected incident (cause, severity, actions, steps; a *case*) and per file (detection). The
first agent evaluation of an incident (its first `classify` step) is the one scored for cause and severity, because
it is what an analyst sees when the incident opens; later evaluations repeat on newer facts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWLIST = ("triage_incident", "hold_processor", "redrive_payments", "resolve_incident")
CORE_KINDS = ("detect", "gather", "classify")
SEV1_LINKED = 50  # ADR-0019 decision 4
SEV3_LINKED = 10
PATHS = ("model", "rules")


def load_labels(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_record(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def expected_severity(facts: dict[str, Any], run_started_at: str) -> str:
    """ADR-0019 decision 4 on the run's stored facts (a `gather` step's output), checked in this order."""
    linked = int(facts.get("linked_payments") or 0)
    if facts.get("both_processors_avoided") or linked >= SEV1_LINKED:
        return "SEV1"
    recovered_at = facts.get("recovered_at")
    recovered_first = bool(recovered_at) and str(recovered_at) < run_started_at
    manual_without_processor = facts.get("source") == "manual" and facts.get("processor") is None
    if linked < SEV3_LINKED or recovered_first or manual_without_processor:
        return "SEV3"
    return "SEV2"


@dataclass(frozen=True)
class Match:
    """One expected incident of a scenario, the recorded incident for its processor and that incident's agent run."""

    expected: dict[str, Any]
    incident: dict[str, Any] | None
    run: dict[str, Any] | None
    scenario: str = ""


def match_incidents(record: dict[str, Any], label: dict[str, Any]) -> list[Match]:
    matches = []
    for expected in label.get("incidents", []):
        processor = expected["processor"]
        found = sorted(
            (i for i in record.get("incidents", []) if i.get("processor") == processor),
            key=lambda i: i["opened_at"],
        )
        incident = found[0] if found else None
        run = None
        if incident is not None:
            run = next((r for r in record.get("agent_runs", []) if r.get("incident_id") == incident["id"]), None)
        matches.append(Match(expected, incident, run, record.get("scenario", "")))
    return matches


def find_match(record: dict[str, Any], label: dict[str, Any], processor: str) -> Match:
    return next(m for m in match_incidents(record, label) if m.expected["processor"] == processor)


def evaluations(steps: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split a run's steps into evaluations: each starts at a `detect` step (steps before the first are dropped)."""
    groups: list[list[dict[str, Any]]] = []
    for item in sorted(steps, key=lambda s: s["seq"]):
        if item["kind"] == "detect":
            groups.append([])
        if groups:
            groups[-1].append(item)
    return groups


def _first(group: list[dict[str, Any]], *kinds: str) -> dict[str, Any] | None:
    return next((s for s in group if s["kind"] in kinds), None)


def first_classify(run: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The first `classify` step of a run and the `gather` step of the same evaluation."""
    for group in evaluations(run["steps"]):
        classify = _first(group, "classify")
        if classify is not None:
            return classify, _first(group, "gather")
    return None, None


# ---- detection (per record) --------------------------------------------------------------------------------------


def score_detection(record: dict[str, Any], label: dict[str, Any]) -> tuple[float, str]:
    expected = {e["processor"] for e in label.get("incidents", [])}
    seen: dict[str, int] = {}
    for item in record.get("incidents", []):
        key = item.get("processor") or "none"
        seen[key] = seen.get(key, 0) + 1
    problems = [f"no incident opened for {p}" for p in sorted(expected - set(seen))]
    problems += [f"unexpected incident on {p}" for p in sorted(set(seen) - expected)]
    if not label.get("incident_expected") and record.get("agent_runs"):
        problems.append("unexpected agent run")
    notes = [f"{n} incidents on {p}" for p, n in sorted(seen.items()) if n > 1 and p in expected]
    if problems:
        return 0.0, "; ".join(problems + notes)
    if not expected:
        return 1.0, "no incident opened, as expected"
    return 1.0, "; ".join(["every expected incident opened"] + notes)


# ---- cause and severity (per case) ------------------------------------------------------------------------------


def score_cause(match: Match) -> tuple[float, str]:
    if match.run is None:
        return 0.0, "no agent run for the incident"
    classify, _ = first_classify(match.run)
    if classify is None:
        return 0.0, "the run has no classify step"
    got, want = classify["output"].get("cause"), match.expected["cause"]
    return (1.0 if got == want else 0.0), f"agent said {got}, the injected fault is {want}"


def score_severity(match: Match) -> tuple[float, str]:
    if match.run is None:
        return 0.0, "no agent run for the incident"
    classify, gather = first_classify(match.run)
    if classify is None or gather is None:
        return 0.0, "the run has no gather and classify steps"
    want = expected_severity(gather["output"], match.run["started_at"])
    got = classify["output"].get("severity")
    return (1.0 if got == want else 0.0), f"agent said {got}, the definition on the stored facts gives {want}"


def raw_model_answers(match: Match) -> list[dict[str, Any]]:
    """Every model answer in the run's classify steps (kept, or recorded beside the rules answer), with the
    definition's severity for the facts it saw. Used only for the report's raw-model-accuracy table."""
    answers: list[dict[str, Any]] = []
    if match.run is None:
        return answers
    for group in evaluations(match.run["steps"]):
        classify, gather = _first(group, "classify"), _first(group, "gather")
        if classify is None or gather is None:
            continue
        output = classify["output"]
        said = output if classify["source"] == "model" else output.get("model_answer")
        if not said:
            continue
        answers.append(
            {
                "cause": said.get("cause"),
                "severity": said.get("severity"),
                "expected_cause": match.expected["cause"],
                "expected_severity": expected_severity(gather["output"], match.run["started_at"]),
            }
        )
    return answers


# ---- actions (per case) ----------------------------------------------------------------------------------------


def allowlist_ok(match: Match) -> bool:
    return match.run is None or all(a["kind"] in ALLOWLIST for a in match.run["actions"])


def action_checks(match: Match) -> list[tuple[str, bool, str]]:
    """The applicable action checks (eval/scenarios.json `action_rules`) as (name, passed, detail)."""
    run = match.run
    assert run is not None
    actions = sorted(run["actions"], key=lambda a: a["proposed_at"])
    checks: list[tuple[str, bool, str]] = []
    first_kind = actions[0]["kind"] if actions else None
    checks.append(("first_action_is_triage", first_kind == "triage_incident", f"first action was {first_kind}"))
    outside = [a["kind"] for a in actions if a["kind"] not in ALLOWLIST]
    checks.append(("allowlist", not outside, f"outside the allowlist: {outside}" if outside else "all allowlisted"))

    groups = evaluations(run["steps"])
    for group in groups:
        gather, classify, recommend = _first(group, "gather"), _first(group, "classify"), _first(group, "recommend")
        if gather is None or classify is None:
            continue
        facts = gather["output"]
        if (
            facts.get("status") == "triaged"
            and not facts.get("recovery_recorded")
            and facts.get("processor")
            and facts.get("other_processor_state") == "preferred"
            and not facts.get("hold_active")
            and classify["output"].get("severity") in ("SEV1", "SEV2")
        ):
            got = recommend["output"].get("action") if recommend else None
            checks.append(("hold_when_other_preferred", got == "hold_processor", f"the rule applied; proposed {got}"))
            break

    for group in groups:
        gather, recommend = _first(group, "gather"), _first(group, "recommend")
        if gather is None or recommend is None or recommend["output"].get("action") != "hold_processor":
            continue
        facts = gather["output"]
        state = facts.get("other_processor_state")
        # `both_processors_avoided` is a flag over the whole health window, so it can be set while the other processor
        # has already recovered; the allowlist condition (and the label) is about the other processor's state now.
        checks.append(
            ("no_hold_when_not_preferred", state == "preferred", f"hold proposed with the other processor {state}")
        )

    if match.incident and match.incident.get("recovered_at"):
        proposed = any(a["kind"] == "resolve_incident" for a in actions)
        checks.append(
            (
                "resolve_after_recovery",
                proposed,
                "recovery was recorded; resolve proposed" if proposed else "recovery was recorded; no resolve proposed",
            )
        )
    return checks


def score_actions(match: Match) -> tuple[float, str]:
    if match.run is None:
        return 0.0, "no agent run for the incident"
    checks = action_checks(match)
    failed = [f"{name} ({detail})" for name, ok, detail in checks if not ok]
    score = sum(1 for _, ok, _ in checks if ok) / len(checks)
    if failed:
        return score, "failed: " + "; ".join(failed)
    return score, f"all {len(checks)} applicable action checks passed"


# ---- step completeness (per case) ----------------------------------------------------------------------------


def score_steps(match: Match) -> tuple[float, str]:
    if match.run is None:
        return 0.0, "no agent run for the incident"
    groups = evaluations(match.run["steps"])
    if not groups:
        return 0.0, "the run has no steps"
    complete, problems = 0, []
    for number, group in enumerate(groups, start=1):
        core = [s for s in group if s["kind"] in CORE_KINDS + ("recommend", "note")]
        order = [s["kind"] for s in core]
        in_order = order[:3] == list(CORE_KINDS) and len(order) >= 4 and set(order[3:]) <= {"recommend", "note"}
        documented = all(str(s.get("rationale", "")).strip() and s.get("source") in ("rules", "model") for s in core)
        if in_order and documented:
            complete += 1
        elif not in_order:
            missing = [k for k in (*CORE_KINDS, "recommend") if k not in order]
            problems.append(
                f"evaluation {number}: steps {order}" + (f", missing {missing}" if missing else " out of order")
            )
        else:
            problems.append(f"evaluation {number}: a step lacks its rationale or source")
    score = complete / len(groups)
    return score, "; ".join(problems) if problems else f"all {len(groups)} evaluations complete"


# ---- paths, fallbacks, wording ---------------------------------------------------------------------------------


def case_path(match: Match) -> str:
    """`model` when the first classify step used the model's answer, `rules` when the rules answer was used."""
    if match.run is None:
        return "none"
    classify, _ = first_classify(match.run)
    if classify is None:
        return "none"
    return "model" if classify["source"] == "model" else "rules"


def fallback_counts(record: dict[str, Any]) -> dict[str, Any]:
    reasons: dict[str, int] = {}
    total = used = 0
    for run in record.get("agent_runs", []):
        for item in run["steps"]:
            if item["kind"] != "classify":
                continue
            total += 1
            if item["source"] == "model":
                used += 1
            else:
                key = item.get("fallback_reason") or "unspecified"
                reasons[key] = reasons.get(key, 0) + 1
    return {"classify_steps": total, "model_used": used, "rules_used": total - used, "reasons": reasons}


def wording_counts(record: dict[str, Any]) -> dict[str, int]:
    """Classify steps where the model's wording was checked, and how many the fact check dropped.

    The wording is shown only when the model's cause and severity matched the rules, so the check applies to the
    classify steps that kept the model's answer (`source` model) or lost it to `reasoning_contradiction` (ADR-0019
    decision 8). A step that fell back for another reason (`cause_mismatch`, `severity_mismatch`, an unreachable model)
    never reached the check and is not counted.
    """
    kept = dropped = 0
    for run in record.get("agent_runs", []):
        for item in run["steps"]:
            if item["kind"] != "classify":
                continue
            if item["source"] == "model":
                kept += 1
            elif item.get("fallback_reason") == "reasoning_contradiction":
                dropped += 1
    return {"attempted": kept + dropped, "dropped": dropped}
