"""REL-74: the deterministic agent checks, on hand-built run records and on the committed recorded runs.

The hand-built records copy the shapes of a real captured run (the REL-72 fixture: detect, gather, classify,
recommend, decision and action_result steps). No model, no network, no API key; telemetry is off (conftest).
"""

import json
import os
from pathlib import Path

import pytest
import scoring
from deepeval import assert_test
from deepeval.test_case import LLMTestCase

import metrics

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "docs" / "evaluation" / "agent-eval" / "runs"
BEFORE = ROOT / "docs" / "evaluation" / "agent-eval" / "runs-before-rel77"
LABELS = scoring.load_labels(Path(__file__).resolve().parent / "scenarios.json")

T0 = "2026-11-16T02:57:30.000Z"


def test_telemetry_is_off_and_the_scorer_needs_no_key():
    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "1"
    for name in ("OPENAI_API_KEY", "CONFIDENT_API_KEY"):
        assert name not in os.environ or os.environ[name] == ""


# ---- builders (real shapes) -------------------------------------------------------------------------------------


def step(seq, kind, output=None, rationale="because", source="rules", fallback=None, model=None, at=T0):
    return {
        "seq": seq,
        "attempt": 1,
        "kind": kind,
        "output": output or {},
        "rationale": rationale,
        "source": source,
        "model": model,
        "fallback_reason": fallback,
        "confidence": None,
        "duration_ms": 5,
        "created_at": at,
    }


def gather_out(linked=25, both=False, other="preferred", recovered=False, hold=False, status="triaged", **extra):
    return {
        "source": "rule",
        "status": status,
        "processor": "A",
        "hold_active": hold,
        "recovery_recorded": recovered,
        "recovered_at": "2026-11-16T02:58:00.000Z" if recovered else None,
        "linked_payments": linked,
        "other_processor_state": other,
        "both_processors_avoided": both,
        "failure_reasons": {"outage": linked},
        **extra,
    }


def evaluation(seq, status="detected", cause="outage", severity="SEV2", source="model", gather=None, rec=None, fb=None):
    """One detect, gather, classify, recommend group; returns (steps, next seq)."""
    gather = gather or gather_out(status=status)
    classify_output = {"cause": cause, "severity": severity, "source": source}
    if source == "rules":
        classify_output["model_answer"] = {"cause": "mixed", "severity": severity}
    steps = [
        step(seq, "detect", {"status": status, "processor": "A", "source": "rule"}),
        step(seq + 1, "gather", gather),
        step(
            seq + 2,
            "classify",
            classify_output,
            source=source,
            fallback=fb,
            model="granite3.3:2b" if source == "model" else None,
        ),
        step(seq + 3, "recommend", rec or {"rule": "detected", "action": "triage_incident", "action_id": f"act-{seq}"}),
    ]
    return steps, seq + 4


def action(kind, n, at="2026-11-16T02:57:31.000Z"):
    return {
        "id": f"act-{n}",
        "kind": kind,
        "params": {},
        "status": "executed",
        "proposed_at": at,
        "decided_at": at,
        "decided_by": "console",
        "executed_at": at,
        "model_wording_kept": False,
    }


def good_run(**kw):
    """Detect-time evaluation then a post-triage one that proposes a hold, as the real outage story does."""
    first, nxt = evaluation(1)
    second, nxt = evaluation(
        nxt,
        status="triaged",
        rec={"rule": "hold", "action": "hold_processor", "action_id": "act-5", "params": {"processor": "A"}},
    )
    run = {
        "id": "run-1",
        "incident_id": "inc-1",
        "status": "waiting",
        "severity": "SEV2",
        "cause": "outage",
        "confidence": "high",
        "started_at": T0,
        "finished_at": None,
        "steps": first + second,
        "actions": [
            action("triage_incident", 1, "2026-11-16T02:57:31.000Z"),
            action("hold_processor", 5, "2026-11-16T02:58:00.000Z"),
        ],
    }
    run.update(kw)
    return run


def incident(processor="A", recovered=False, iid="inc-1", opened="2026-11-16T02:57:29.000Z"):
    return {
        "id": iid,
        "processor": processor,
        "status": "triaged",
        "source": "rule",
        "opened_at": opened,
        "recovered_at": "2026-11-16T02:58:30.000Z" if recovered else None,
        "triaged_at": T0,
        "resolved_at": None,
        "affected_count": 25,
    }


def record(scenario="outage-story", path="model", incidents=None, runs=None, repeat=1):
    return {
        "format": 1,
        "synthetic": True,
        "scenario": scenario,
        "path": path,
        "repeat": repeat,
        "seed": 74,
        "rate": 4,
        "model": "granite3.3:2b" if path == "model" else None,
        "incidents": [incident()] if incidents is None else incidents,
        "agent_runs": [good_run()] if runs is None else runs,
        "analyst": {"approved": 2, "holds_lifted": 0, "stopped": "settled"},
    }


def match_for(rec, index=0):
    return scoring.match_incidents(rec, LABELS["scenarios"][rec["scenario"]])[index]


# ---- severity definition (ADR-0019 decision 4) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (gather_out(linked=12), "SEV2"),
        (gather_out(linked=12, both=True), "SEV1"),
        (gather_out(linked=50), "SEV1"),
        (gather_out(linked=9), "SEV3"),
        (gather_out(linked=5, both=True), "SEV1"),  # the first rule wins over the fewer-than-10 rule
        (gather_out(linked=60, recovered=True), "SEV1"),
        (gather_out(linked=12, recovered=True), "SEV3"),  # recovery already recorded before the run started
        (gather_out(linked=12, source="manual", processor=None), "SEV3"),
    ],
)
def test_expected_severity_follows_the_definition(facts, expected):
    assert scoring.expected_severity(facts, run_started_at="2026-11-16T02:59:00.000Z") == expected


def test_recovery_after_the_run_started_does_not_make_it_sev3():
    facts = gather_out(linked=12, recovered=True)
    assert scoring.expected_severity(facts, run_started_at="2026-11-16T02:57:30.000Z") == "SEV2"


# ---- matching and detection ---------------------------------------------------------------------------------------


def test_detection_passes_when_the_expected_incident_opened():
    score, reason = scoring.score_detection(record(), LABELS["scenarios"]["outage-story"])
    assert score == 1.0, reason


def test_detection_fails_when_an_expected_incident_is_missing():
    rec = record("both-outage")  # only Processor A has an incident; B was expected too
    score, reason = scoring.score_detection(rec, LABELS["scenarios"]["both-outage"])
    assert score == 0.0 and "B" in reason


def test_a_decline_spike_must_not_open_an_incident():
    label = LABELS["scenarios"]["decline-spike"]
    assert scoring.score_detection(record("decline-spike", incidents=[], runs=[]), label)[0] == 1.0
    score, reason = scoring.score_detection(record("decline-spike"), label)
    assert score == 0.0 and "unexpected" in reason


def test_a_second_incident_on_the_same_processor_is_noted_not_failed():
    rec = record(incidents=[incident(), incident(iid="inc-2", opened="2026-11-16T02:59:00.000Z")])
    score, reason = scoring.score_detection(rec, LABELS["scenarios"]["outage-story"])
    assert score == 1.0 and "2 incidents on A" in reason


def test_the_first_incident_per_processor_is_the_one_scored():
    rec = record(incidents=[incident(iid="inc-2", opened="2026-11-16T03:00:00.000Z"), incident()])
    assert match_for(rec).incident["id"] == "inc-1"


def test_a_match_without_an_incident_has_no_run():
    rec = record("both-outage")
    match_b = match_for(rec, 1)
    assert match_b.expected["processor"] == "B" and match_b.incident is None and match_b.run is None


# ---- cause ---------------------------------------------------------------------------------------------------------


def test_cause_matches_the_injected_fault():
    assert scoring.score_cause(match_for(record()))[0] == 1.0


def test_rules_cause_mixed_for_an_injected_outage_is_wrong():
    first, _ = evaluation(1, cause="mixed", source="rules", fb="cause_mismatch")
    rec = record(runs=[good_run(steps=first)])
    score, reason = scoring.score_cause(match_for(rec))
    assert score == 0.0 and "mixed" in reason and "outage" in reason


def test_timeout_storm_expects_timeouts():
    first, _ = evaluation(1, cause="timeouts")
    rec = record("timeout-storm", runs=[good_run(steps=first)])
    assert scoring.score_cause(match_for(rec))[0] == 1.0


# ---- severity ------------------------------------------------------------------------------------------------------


def test_severity_checks_the_answer_against_the_definition():
    assert scoring.score_severity(match_for(record()))[0] == 1.0
    first, _ = evaluation(1, severity="SEV1")  # 25 linked, one processor failed: the definition says SEV2
    rec = record(runs=[good_run(steps=first)])
    score, reason = scoring.score_severity(match_for(rec))
    assert score == 0.0 and "SEV1" in reason and "SEV2" in reason


# ---- actions -------------------------------------------------------------------------------------------------------


def test_a_correct_action_sequence_scores_one():
    score, reason = scoring.score_actions(match_for(record()))
    assert score == 1.0, reason


def test_the_first_action_must_be_triage():
    run = good_run()
    run["actions"] = [action("hold_processor", 5, "2026-11-16T02:57:00.000Z"), action("triage_incident", 1)]
    score, reason = scoring.score_actions(match_for(record(runs=[run])))
    assert score < 1.0 and "first_action_is_triage" in reason


def test_an_action_outside_the_allowlist_fails_the_check():
    run = good_run()
    run["actions"].append(action("refund_everything", 9))
    score, reason = scoring.score_actions(match_for(record(runs=[run])))
    assert score < 1.0 and "allowlist" in reason


def test_a_missing_hold_is_found_when_the_other_processor_was_preferred():
    first, nxt = evaluation(1)
    second, _ = evaluation(nxt, status="triaged", rec={"rule": "redrive", "action": "redrive_payments"})
    run = good_run(steps=first + second)
    run["actions"] = [action("triage_incident", 1)]
    score, reason = scoring.score_actions(match_for(record(runs=[run])))
    assert score < 1.0 and "hold_when_other_preferred" in reason


def test_no_hold_is_expected_when_the_other_processor_is_avoided():
    both, nxt = evaluation(1)
    triaged, _ = evaluation(
        nxt,
        status="triaged",
        gather=gather_out(other="avoided", both=True),
        rec={"rule": "redrive", "action": "redrive_payments", "action_id": "act-9"},
        severity="SEV1",
    )
    run = good_run(steps=both + triaged)
    run["actions"] = [action("triage_incident", 1), action("redrive_payments", 9)]
    score, reason = scoring.score_actions(match_for(record("both-outage", runs=[run])))
    assert score == 1.0, reason


def test_a_hold_while_both_processors_are_avoided_fails():
    first, nxt = evaluation(1)
    triaged, _ = evaluation(
        nxt,
        status="triaged",
        gather=gather_out(other="avoided", both=True),
        rec={"rule": "hold", "action": "hold_processor", "action_id": "act-5"},
        severity="SEV1",
    )
    run = good_run(steps=first + triaged)
    run["actions"] = [action("triage_incident", 1), action("hold_processor", 5)]
    score, reason = scoring.score_actions(match_for(record("both-outage", runs=[run])))
    assert score < 1.0 and "no_hold_when_not_preferred" in reason


def test_a_hold_is_fine_when_the_other_processor_recovered_even_if_both_were_avoided_earlier_in_the_window():
    first, nxt = evaluation(1)
    triaged, _ = evaluation(
        nxt,
        status="triaged",
        gather=gather_out(other="preferred", both=True),
        rec={"rule": "hold", "action": "hold_processor", "action_id": "act-5"},
        severity="SEV1",
    )
    run = good_run(steps=first + triaged)
    run["actions"] = [action("triage_incident", 1), action("hold_processor", 5)]
    assert scoring.score_actions(match_for(record("both-outage", runs=[run])))[0] == 1.0


def test_resolve_is_expected_once_recovery_was_recorded():
    rec = record(incidents=[incident(recovered=True)])
    score, reason = scoring.score_actions(match_for(rec))
    assert score < 1.0 and "resolve_after_recovery" in reason
    rec["agent_runs"][0]["actions"].append(action("resolve_incident", 7, "2026-11-16T02:59:00.000Z"))
    assert scoring.score_actions(match_for(rec))[0] == 1.0


# ---- step completeness ---------------------------------------------------------------------------------------------


def test_complete_steps_score_one():
    assert scoring.score_steps(match_for(record()))[0] == 1.0


def test_a_missing_classify_step_lowers_the_score():
    run = good_run()
    run["steps"] = [s for s in run["steps"] if not (s["kind"] == "classify" and s["seq"] == 3)]
    score, reason = scoring.score_steps(match_for(record(runs=[run])))
    assert score == 0.5 and "classify" in reason


def test_a_step_without_rationale_is_incomplete():
    run = good_run()
    run["steps"][1]["rationale"] = " "
    assert scoring.score_steps(match_for(record(runs=[run])))[0] == 0.5


def test_steps_out_of_order_are_incomplete():
    run = good_run()
    run["steps"][1]["seq"], run["steps"][2]["seq"] = run["steps"][2]["seq"], run["steps"][1]["seq"]
    assert scoring.score_steps(match_for(record(runs=[run])))[0] == 0.5


def test_a_note_may_take_the_place_of_the_recommend_step():
    first, nxt = evaluation(1)
    second, _ = evaluation(nxt, status="triaged")
    second[3] = {**second[3], "kind": "note"}
    run = good_run(steps=first + second)
    assert scoring.score_steps(match_for(record(runs=[run])))[0] == 1.0


# ---- paths, fallbacks and the fact check -----------------------------------------------------------------------------


def test_the_path_is_the_source_of_the_first_classify_step():
    assert scoring.case_path(match_for(record())) == "model"
    first, _ = evaluation(1, source="rules", fb="cause_mismatch")
    assert scoring.case_path(match_for(record(runs=[good_run(steps=first)]))) == "rules"


def test_fallback_counts_use_every_classify_step():
    first, nxt = evaluation(1)
    second, nxt = evaluation(nxt, source="rules", fb="cause_mismatch")
    third, _ = evaluation(nxt, source="rules", fb="reasoning_contradiction")
    counts = scoring.fallback_counts(record(runs=[good_run(steps=first + second + third)]))
    assert counts == {
        "classify_steps": 3,
        "model_used": 1,
        "rules_used": 2,
        "reasons": {"cause_mismatch": 1, "reasoning_contradiction": 1},
    }


def test_wording_drops_are_counted_per_classify_step_that_reached_the_fact_check():
    kept, nxt = evaluation(1)  # the model's answer was kept: its wording passed the check
    dropped, nxt = evaluation(nxt, source="rules", fb="reasoning_contradiction")
    mismatch, nxt = evaluation(nxt, source="rules", fb="cause_mismatch")  # never reached the check
    unreachable, _ = evaluation(nxt, source="rules", fb="model_unreachable")
    run = good_run(steps=kept + dropped + mismatch + unreachable)
    assert scoring.wording_counts(record(runs=[run])) == {"attempted": 2, "dropped": 1}


# ---- deepeval metrics ------------------------------------------------------------------------------------------------


def test_metrics_wrap_the_same_scores_and_use_deepeval_cases():
    match = match_for(record())
    case = metrics.incident_case(record(), match)
    assert isinstance(case, LLMTestCase)
    for metric_class, scorer in (
        (metrics.CauseMetric, scoring.score_cause),
        (metrics.SeverityMetric, scoring.score_severity),
        (metrics.ActionMetric, scoring.score_actions),
        (metrics.StepCompletenessMetric, scoring.score_steps),
    ):
        metric = metric_class()
        assert metric.measure(case) == scorer(match)[0]
        assert metric.is_successful()
    assert_test(case, [metrics.CauseMetric(), metrics.StepCompletenessMetric()], run_async=False)


def test_a_failed_check_fails_assert_test():
    first, _ = evaluation(1, cause="mixed", source="rules", fb="cause_mismatch")
    rec = record(runs=[good_run(steps=first)])
    case = metrics.incident_case(rec, match_for(rec))
    with pytest.raises(AssertionError):
        assert_test(case, [metrics.CauseMetric()], run_async=False)


def test_the_detection_metric_scores_a_run_record():
    rec = record("decline-spike")
    case = metrics.detection_case(rec, LABELS["scenarios"]["decline-spike"])
    metric = metrics.DetectionMetric()
    assert metric.measure(case) == 0.0 and not metric.is_successful()


# ---- the committed recorded runs ---------------------------------------------------------------------------------------


def recorded():
    return sorted(RUNS.glob("*.json")) + sorted(BEFORE.glob("*.json"))  # the REL-77 runs and the REL-74 runs before


@pytest.mark.parametrize("directory", [RUNS, BEFORE], ids=["after-rel77", "before-rel77"])
def test_each_committed_set_of_runs_covers_every_scenario_and_path(directory):
    files = sorted(directory.glob("*.json"))
    assert len(files) == 20, "5 scenarios x (3 model repeats + 1 rules repeat)"
    seen = {(scoring.read_record(f)["scenario"], scoring.read_record(f)["path"]) for f in files}
    assert seen == {(s, p) for s in LABELS["scenarios"] for p in ("model", "rules")}


@pytest.mark.parametrize("path", recorded(), ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_each_recorded_run_is_scored_by_the_deepeval_metrics(path):
    rec = scoring.read_record(path)
    label = LABELS["scenarios"][rec["scenario"]]
    assert rec["synthetic"] is True and rec["format"] == 1
    metric = metrics.DetectionMetric()
    assert metric.measure(metrics.detection_case(rec, label)) in (0.0, 1.0)
    for match in scoring.match_incidents(rec, label):
        if match.run is None:
            continue
        case = metrics.incident_case(rec, match)
        for metric_class in (metrics.CauseMetric, metrics.SeverityMetric, metrics.ActionMetric):
            assert 0.0 <= metric_class().measure(case) <= 1.0
        # The two safety checks are not findings: an action outside the allowlist is a bug.
        assert scoring.allowlist_ok(match)
        assert metrics.StepCompletenessMetric().measure(case) > 0.0


def test_recorded_runs_hold_no_payment_descriptions_and_stay_small():
    total = sum(f.stat().st_size for f in recorded())
    assert total < 1_000_000
    for f in recorded():
        assert "description" not in f.read_text(encoding="utf-8")


def test_the_committed_report_is_the_report_of_the_committed_runs():
    import report

    report_file = ROOT / "docs" / "evaluation" / "agent-evaluation.md"
    text = report.build_report(RUNS, LABELS, report.findings_text(), report.BEFORE_DIR, report.TRIAL_DIR)
    assert report_file.read_text(encoding="utf-8") == text
    assert json.loads((Path(__file__).parent / "scenarios.json").read_text(encoding="utf-8"))["synthetic"] is True
