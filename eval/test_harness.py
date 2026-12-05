"""REL-74: the evaluation harness (scripts/agent_eval.py) and the report, on fakes: no Docker, no model, no network."""

import json
from pathlib import Path

import agent_eval as h
import pytest
import report
import scoring
from generator.scenarios import SCENARIOS

LABELS = scoring.load_labels(Path(__file__).resolve().parent / "scenarios.json")


# ---- plan and resume ----------------------------------------------------------------------------------------------


def test_the_plan_is_three_model_repeats_and_one_rules_run_per_scenario():
    plan = h.plan_runs(LABELS)
    assert len(plan) == 20
    assert [(s.scenario, s.path, s.repeat) for s in plan[:5]] == [
        ("outage-story", "model", 1),
        ("outage-story", "model", 2),
        ("outage-story", "model", 3),
        ("outage-story", "rules", 1),
        ("both-outage", "model", 1),
    ]


def test_every_labelled_scenario_is_a_generator_scenario_and_the_fault_end_matches():
    for name, label in LABELS["scenarios"].items():
        assert name in SCENARIOS
        steps = SCENARIOS[name].steps
        assert label["fault_end_index"] == max((s.at_index for s in steps), default=0), name


def test_run_names_are_stable_file_names():
    assert h.run_name(h.RunSpec("timeout-storm", "model", 2)) == "timeout-storm__model__2"


def test_resume_skips_runs_already_recorded(tmp_path):
    plan = h.plan_runs(LABELS)
    h.write_record(tmp_path, plan[0], {"format": 1, "scenario": plan[0].scenario, "path": "model", "repeat": 1})
    (tmp_path / "outage-story__model__2.json").write_text("{ not json", encoding="utf-8")  # half-written: redo it
    todo = h.remaining(plan, tmp_path)
    assert plan[0] not in todo and plan[1] in todo and len(todo) == 19


def test_a_record_is_written_as_sorted_json_with_lf_and_replaced_whole(tmp_path):
    spec = h.RunSpec("quiet", "rules", 1)
    path = h.write_record(tmp_path, spec, {"format": 1, "b": 2, "a": 1})
    text = path.read_bytes().decode("utf-8")
    assert "\r" not in text and text.endswith("\n") and text.index('"a"') < text.index('"b"')
    assert not list(tmp_path.glob("*.tmp"))


def test_the_model_path_uses_the_host_model_and_the_rules_path_an_unreachable_address():
    assert h.ollama_url("model", "http://host.docker.internal:11434") == "http://host.docker.internal:11434"
    assert h.ollama_url("rules", "http://host.docker.internal:11434") == "http://127.0.0.1:9"


def test_the_part_budget_stops_new_runs_before_the_two_hour_limit():
    assert h.budget_left(started=0.0, now=60.0, max_minutes=100, per_run_minutes=10) is True
    assert h.budget_left(started=0.0, now=95 * 60.0, max_minutes=100, per_run_minutes=10) is False


def test_restore_count_is_the_number_of_steps_that_end_a_fault():
    assert [
        h.restore_count(SCENARIOS[n]) for n in ("outage-story", "both-outage", "timeout-storm", "decline-spike")
    ] == [
        1,
        2,
        1,
        1,
    ]
    assert h.restore_count(SCENARIOS["quiet"]) == 0


def test_the_fault_is_over_when_every_restoring_call_has_been_made():
    from generator.scenarios import ProfileStep

    client = h.FaultClient("http://127.0.0.1:8000", "http://127.0.0.1:8101", "k", lambda *a: (200, "{}"))
    both = SCENARIOS["both-outage"]
    assert not h.fault_over(client, both)
    client.set_outage("a", True)
    client.set_outage("b", False)
    assert not h.fault_over(client, both)
    client.set_outage("a", False)
    assert h.fault_over(client, both)
    storm = SCENARIOS["timeout-storm"]
    client = h.FaultClient("http://127.0.0.1:8000", "http://127.0.0.1:8101", "k", lambda *a: (200, "{}"))
    client.set_profile("a", {**ProfileStep.default_profile("a"), "timeout_rate": 0.6})
    assert not h.fault_over(client, storm)
    client.set_profile("a", ProfileStep.default_profile("a"))
    assert h.fault_over(client, storm)
    assert not h.fault_over(client, SCENARIOS["quiet"])


# ---- the analyst loop ---------------------------------------------------------------------------------------------


class FakeApi:
    def __init__(self):
        self.incidents_list: list[dict] = []
        self.run_items: list[dict] = []
        self.details: dict[str, dict] = {}
        self.holds_active: list[dict] = []
        self.approved: list[tuple[str, str]] = []
        self.rejected: list[tuple[str, str, str]] = []
        self.lifted: list[str] = []
        self.approve_status = 200

    def incidents(self):
        return self.incidents_list

    def runs(self):
        return self.run_items

    def run(self, run_id):
        return self.details[run_id]

    def approve(self, run_id, action_id):
        self.approved.append((run_id, action_id))
        return self.approve_status

    def reject(self, run_id, action_id, reason):
        self.rejected.append((run_id, action_id, reason))
        return 200

    def holds(self):
        return self.holds_active

    def lift(self, hold_id):
        self.lifted.append(hold_id)
        return 200


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def pending_detail(run_id="r1", actions=(("a1", "pending"),)):
    return {"id": run_id, "actions": [{"id": a, "kind": "triage_incident", "status": s} for a, s in actions]}


def analyst(api, clock=None, **kw):
    return h.Analyst(api, clock or Clock(), **kw), api


def test_the_analyst_approves_each_pending_action_once():
    api = FakeApi()
    api.incidents_list = [{"id": "i1"}]
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 4,
            "pending_action_count": 1,
        }
    ]
    api.details = {"r1": pending_detail()}
    a, _ = analyst(api)
    a.poll(False)
    a.poll(False)  # the same action is still pending in the fake: it is not approved twice
    assert api.approved == [("r1", "a1")]
    assert a.events[0]["action_id"] == "a1" and a.events[0]["http_status"] == 200


def test_a_refused_approval_is_recorded_and_not_retried():
    api = FakeApi()
    api.approve_status = 409
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 4,
            "pending_action_count": 1,
        }
    ]
    api.details = {"r1": pending_detail()}
    a, _ = analyst(api)
    a.poll(False)
    a.poll(False)
    assert len(api.approved) == 1 and a.events[0]["http_status"] == 409


def test_holds_are_lifted_only_once_the_fault_has_ended():
    api = FakeApi()
    api.holds_active = [{"id": "h1", "processor": "A"}]
    a, _ = analyst(api)
    a.poll(False)
    assert api.lifted == []
    a.poll(True)
    assert api.lifted == ["h1"] and a.holds_lifted == 1


def test_a_hold_proposed_after_the_fault_ended_is_rejected_not_approved():
    api = FakeApi()
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 9,
            "pending_action_count": 1,
        }
    ]
    api.details = {"r1": {"id": "r1", "actions": [{"id": "a2", "kind": "hold_processor", "status": "pending"}]}}
    a, _ = analyst(api)
    a.poll(False)  # during the outage a hold is approved
    assert api.approved == [("r1", "a2")] and api.rejected == []
    api.details = {"r1": {"id": "r1", "actions": [{"id": "a3", "kind": "hold_processor", "status": "pending"}]}}
    a.poll(True)
    assert api.approved == [("r1", "a2")] and api.rejected[0][:2] == ("r1", "a3")
    assert [e["event"] for e in a.events] == ["approve", "reject"] and a.approved == 1


def test_other_actions_are_still_approved_after_the_fault_ended():
    api = FakeApi()
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 9,
            "pending_action_count": 1,
        }
    ]
    api.details = {"r1": {"id": "r1", "actions": [{"id": "a9", "kind": "resolve_incident", "status": "pending"}]}}
    a, _ = analyst(api)
    a.poll(True)
    assert api.approved == [("r1", "a9")] and api.rejected == []


def test_a_hold_is_not_lifted_while_the_fault_is_still_on():
    api = FakeApi()
    api.holds_active = [{"id": "h1", "processor": "A"}]
    a, _ = analyst(api)
    a.poll(False)
    assert api.lifted == []


def test_no_incident_ends_the_run_as_quiet_after_a_short_wait():
    clock = Clock()
    a, api = analyst(FakeApi(), clock, quiet_seconds=25)
    a.poll(False)
    assert a.finished(generator_done_at=None) is None
    assert a.finished(generator_done_at=0.0) is None
    clock.now = 26
    assert a.finished(generator_done_at=0.0) == "quiet"


def final_run(run_id="r1", incident="i1"):
    return {
        "id": run_id,
        "incident_id": incident,
        "status": "completed",
        "is_final": True,
        "step_count": 12,
        "pending_action_count": 0,
    }


def test_every_incident_with_a_final_run_ends_the_run_as_completed():
    clock = Clock()
    api = FakeApi()
    api.incidents_list = [{"id": "i1"}, {"id": "i2"}]
    api.run_items = [final_run("r1", "i1")]
    a, _ = analyst(api, clock)
    a.poll(False)
    assert a.finished(generator_done_at=0.0) is None  # i2 has no final run yet
    api.run_items.append(final_run("r2", "i2"))
    a.poll(False)
    assert a.finished(generator_done_at=0.0) == "completed"


def test_a_run_that_stops_changing_is_settled_not_waited_for_ever():
    clock = Clock()
    api = FakeApi()
    api.incidents_list = [{"id": "i1"}]
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 8,
            "pending_action_count": 0,
        }
    ]
    a, _ = analyst(api, clock, settle_seconds=90, post_seconds=420)
    a.poll(False)
    clock.now = 60
    a.poll(False)
    assert a.finished(generator_done_at=0.0) is None
    clock.now = 91
    a.poll(False)
    assert a.finished(generator_done_at=0.0) == "settled"


def test_a_run_that_keeps_changing_stops_at_the_time_limit():
    clock = Clock()
    api = FakeApi()
    api.incidents_list = [{"id": "i1"}]
    a, _ = analyst(api, clock, settle_seconds=90, post_seconds=420)
    for second in range(0, 430, 30):
        clock.now = second
        api.run_items = [
            {
                "id": "r1",
                "incident_id": "i1",
                "status": "running",
                "is_final": False,
                "step_count": second,
                "pending_action_count": 0,
            }
        ]
        a.poll(False)
    assert a.finished(generator_done_at=0.0) == "time_limit"


# ---- recording format ----------------------------------------------------------------------------------------------


def detail():
    long_text = "x" * 900
    return {
        "id": "r1",
        "incident_id": "i1",
        "status": "completed",
        "severity": "SEV2",
        "cause": "outage",
        "confidence": "high",
        "started_at": "t0",
        "finished_at": "t1",
        "attempt": 1,
        "lease_expires_at": None,
        "steps": [
            {
                "seq": 1,
                "attempt": 1,
                "kind": "classify",
                "inputs": {"big": "x"},
                "rationale": long_text,
                "output": {
                    "cause": "outage",
                    "severity": "SEV2",
                    "source": "model",
                    "model_answer": {"cause": "mixed", "severity": "SEV1", "reasoning": long_text},
                },
                "source": "model",
                "model": "granite3.3:2b",
                "fallback_reason": None,
                "confidence": "high",
                "duration_ms": 900,
                "created_at": "t",
            },
            {
                "seq": 2,
                "attempt": 1,
                "kind": "recommend",
                "inputs": {},
                "rationale": "r",
                "output": {"action": "triage_incident", "model_wording": long_text},
                "source": "rules",
                "model": None,
                "fallback_reason": None,
                "confidence": "high",
                "duration_ms": 0,
                "created_at": "t",
            },
        ],
        "actions": [
            {
                "id": "a1",
                "kind": "triage_incident",
                "params": {},
                "status": "executed",
                "is_final": True,
                "rationale": long_text,
                "confidence": "high",
                "proposed_at": "p",
                "expires_at": "e",
                "decided_at": "d",
                "decided_by": "eval-analyst",
                "decision_reason": None,
                "executed_at": "x",
                "result": {"status": "triaged"},
                "model_wording": long_text,
            }
        ],
    }


def test_compact_run_drops_inputs_and_free_text_but_keeps_the_scoring_fields():
    out = h.compact_run(detail())
    classify, recommend = out["steps"]
    assert "inputs" not in classify and len(classify["rationale"]) <= 300
    assert classify["output"]["model_answer"] == {"cause": "mixed", "severity": "SEV1"}
    assert "model_wording" not in recommend["output"] and recommend["output"]["model_wording_kept"] is True
    assert out["actions"][0]["model_wording_kept"] is True and "rationale" not in out["actions"][0]
    assert out["severity"] == "SEV2" and out["cause"] == "outage"
    assert len(json.dumps(out)) < 3000


def test_a_built_record_has_the_fields_the_scorer_reads(tmp_path):
    spec = h.RunSpec("outage-story", "model", 1)
    incidents = [
        {
            "id": "i1",
            "processor": "A",
            "status": "resolved",
            "source": "rule",
            "title": "t",
            "opened_at": "o",
            "recovered_at": "r",
            "triaged_at": "t",
            "resolved_at": "s",
            "affected_count": 25,
            "created_at": "c",
            "opened_by_event_id": 4,
        }
    ]
    rec = h.build_record(
        spec,
        LABELS,
        model_name="granite3.3:2b",
        started_at="s",
        finished_at="f",
        generator={"sent": 90},
        incidents=incidents,
        details=[detail()],
        analyst={"approved": 1, "holds_lifted": 0, "stopped": "completed"},
    )
    assert rec["format"] == 1 and rec["synthetic"] is True and rec["path"] == "model" and rec["seed"] == 74
    assert rec["incidents"][0]["affected_count"] == 25 and "title" not in rec["incidents"][0]
    assert rec["agent_runs"][0]["id"] == "r1" and rec["model"] == "granite3.3:2b"
    path = h.write_record(tmp_path, spec, rec)
    assert scoring.read_record(path) == rec


def test_the_rules_path_records_no_model_name():
    rec = h.build_record(
        h.RunSpec("quiet", "rules", 1),
        LABELS,
        model_name="granite3.3:2b",
        started_at="s",
        finished_at="f",
        generator={},
        incidents=[],
        details=[],
        analyst={"approved": 0, "holds_lifted": 0, "stopped": "quiet"},
    )
    assert rec["model"] is None


# ---- the report ----------------------------------------------------------------------------------------------------


def test_spread_is_the_range_over_the_repeats():
    assert report.spread([1.0, 0.5, 1.0]) == pytest.approx(0.5)
    assert report.spread([1.0]) == 0.0
    assert report.spread([]) == 0.0


def test_mean_ignores_missing_scores():
    assert report.mean([1.0, None, 0.0]) == 0.5
    assert report.mean([]) is None


def test_the_report_states_every_required_section(tmp_path):
    from test_agent_eval import good_run, record

    for n in (1, 2, 3):
        rec = record(repeat=n)
        rec["agent_runs"] = [good_run()]
        h.write_record(tmp_path, h.RunSpec("outage-story", "model", n), rec)
    h.write_record(tmp_path, h.RunSpec("outage-story", "rules", 1), record(path="rules"))
    quiet = record("quiet", incidents=[], runs=[])
    h.write_record(tmp_path, h.RunSpec("quiet", "model", 1), quiet)
    text = report.build_report(tmp_path, LABELS, "Findings go here.")
    for needle in (
        "# Agent evaluation",
        "synthetic",
        "Rules-only baseline",
        "Fallback rate",
        "Model wording dropped by the fact check",
        "Reproducibility",
        "tolerance",
        "outage-story",
        "Findings go here.",
    ):
        assert needle in text, needle
    assert "\r" not in text and text.endswith("\n")
    assert report.build_report(tmp_path, LABELS, "Findings go here.") == text  # deterministic


def test_the_report_lists_where_the_agent_is_wrong(tmp_path):
    from test_agent_eval import evaluation, good_run, record

    first, _ = evaluation(1, cause="mixed", source="rules", fb="cause_mismatch")
    rec = record(path="rules", runs=[good_run(steps=first)])
    h.write_record(tmp_path, h.RunSpec("outage-story", "rules", 1), rec)
    text = report.build_report(tmp_path, LABELS, "")
    assert "Where the agent is wrong" in text and "mixed" in text


# --- REL-77: the trial analyst only lifts the hold; its record counts the proposals after the lift ----------------


def test_the_trial_analyst_lifts_the_hold_but_approves_a_later_hold_instead_of_rejecting_it():
    api = FakeApi()
    api.holds_active = [{"id": "h1", "processor": "A"}]
    api.run_items = [
        {
            "id": "r1",
            "incident_id": "i1",
            "status": "waiting",
            "is_final": False,
            "step_count": 9,
            "pending_action_count": 1,
        }
    ]
    api.details = {"r1": {"id": "r1", "actions": [{"id": "a3", "kind": "hold_processor", "status": "pending"}]}}
    a = h.Analyst(api, Clock(), reject_holds=False, stamp=lambda: "2026-11-16T10:00:00Z")
    a.poll(True)
    assert api.rejected == [] and api.approved == [("r1", "a3")] and api.lifted == ["h1"]
    assert a.events[-1] == {"event": "lift_hold", "hold_id": "h1", "processor": "A", "at": "2026-11-16T10:00:00Z"}


def test_the_trial_record_counts_hold_proposals_after_the_first_lift():
    def action(kind, at):
        return {"kind": kind, "status": "executed", "proposed_at": at, "decided_at": at}

    run = {
        "status": "completed",
        "severity": "SEV2",
        "cause": "outage",
        "started_at": "t0",
        "finished_at": "t9",
        "steps": [{}, {}, {}],
        "actions": [
            action("triage_incident", "2026-11-16T10:00:01Z"),
            action("hold_processor", "2026-11-16T10:00:05Z"),
            action("hold_processor", "2026-11-16T10:00:30Z"),
        ],
    }
    record = {
        "scenario": "outage-story",
        "path": "model",
        "seed": 74,
        "rate": 4,
        "incidents": [],
        "agent_runs": [run],
        "analyst": {"events": [{"event": "lift_hold", "at": "2026-11-16T10:00:20Z"}], "approved": 3},
    }
    trial = h.trial_record(record)
    assert trial["action_kinds"] == {"hold_processor": 2, "triage_incident": 1}
    assert trial["hold_proposals_after_lift"] == 1 and trial["step_count"] == 3
    assert trial["first_lift_at"] == "2026-11-16T10:00:20Z"
    none_lifted = h.trial_record({**record, "analyst": {"events": [], "approved": 0}})
    assert none_lifted["hold_proposals_after_lift"] == 0 and none_lifted["first_lift_at"] is None


def test_the_report_sets_the_after_runs_beside_the_before_runs_and_the_two_trials(tmp_path):
    from test_agent_eval import evaluation, good_run, record

    before, after, trials = tmp_path / "before", tmp_path / "after", tmp_path / "trial"
    first, _ = evaluation(1, cause="outage", source="rules", fb="severity_mismatch")
    for directory, steps in ((before, first), (after, None)):
        for n in (1, 2):
            rec = record(repeat=n)
            rec["agent_runs"] = [good_run(steps=steps)] if steps else [good_run()]
            h.write_record(directory, h.RunSpec("outage-story", "model", n), rec)
    trials.mkdir()
    (trials / "outage-story__model__approve-all-after-outage.json").write_text(
        json.dumps(
            {
                "action_kinds": {"hold_processor": 27, "triage_incident": 1},
                "step_count": 202,
                "run": {"status": "completed"},
            }
        ),
        encoding="utf-8",
    )
    (trials / "lift-after-fix.json").write_text(
        json.dumps(
            {
                "action_kinds": {"hold_processor": 1, "triage_incident": 1},
                "hold_proposals_after_lift": 0,
                "step_count": 20,
                "run": [{"status": "completed"}],
            }
        ),
        encoding="utf-8",
    )
    text = report.build_report(after, LABELS, "", before, trials)
    for needle in (
        "## Before and after the REL-77 fixes",
        "### Scores",
        "Path of the first classify step",
        "Fallback rate (model stack",
        "Model wording dropped by the fact check (model stack)",
        "### The lifted-hold trial",
        "| 27 | not recorded |",
        "| 1 | 0 |",
        "severity_mismatch",
    ):
        assert needle in text, needle
    assert report.build_report(after, LABELS, "", before, trials) == text
    assert "Before and after" not in report.build_report(after, LABELS, "")  # no before set, no section
