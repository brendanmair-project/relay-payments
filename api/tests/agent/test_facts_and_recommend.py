"""REL-70: gathering evidence from real rows, and the four recommendation rules in order."""

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from app.agent.classify import ClassifyResult
from app.agent.facts import RunFacts, facts_inputs, gather_facts
from app.agent.recommend import choose, write_recommendation
from app.agent.store import StaleAttemptError
from app.core.correlation import bind_correlation_id
from app.db.models import PaymentEvent
from app.services.transitions import create_payment
from tests.agent.helpers import (
    NOW,
    Factory,
    actions,
    facts,
    finalize_payments,
    make_action,
    make_hold,
    make_incident,
    make_run,
    outage_incident,
    run_steps,
)
from tests.incidents.helpers import SENTINEL, health, rescue, seed_failure


def gathered(factory: Factory, incident_id: uuid.UUID, run_id: uuid.UUID | None = None) -> RunFacts:
    run_id = run_id or make_run(factory, incident_id)
    with factory() as session:
        return gather_facts(session, run_id, datetime.now(UTC))


def test_gather_reads_links_reasons_health_and_redrivable_payments(factory: Factory) -> None:
    incident = outage_incident(factory, failures=12, reasons=["outage", "outage", "timeout"], a="avoided", b="avoided")
    f = gathered(factory, incident)
    assert (f.processor, f.source, f.status, f.linked_count) == ("A", "rule", "detected", 12)
    assert f.failure_counts == {"outage": 8, "timeout": 4}
    assert len(f.events) == 12
    assert f.both_avoided is True
    assert f.health["A"]["avoided"] == 1 and f.health["B"]["avoided"] == 1
    assert f.redrivable == 12  # every linked payment is still `received`
    assert f.recovery_recorded is False
    assert f.window_end >= f.window_start


def test_gather_marks_recovery_and_counts_only_payments_that_can_be_redriven(factory: Factory) -> None:
    incident = outage_incident(factory, failures=3, a="preferred", b="preferred", recovered=True)
    with factory() as session:
        pids = [r[0] for r in session.execute(sa.text("SELECT payment_id FROM incident_payments")).all()]
    rescue(factory, pids[0])  # captured: not re-drivable
    f = gathered(factory, incident)
    assert f.recovery_recorded is True
    assert f.redrivable == 2
    assert f.both_avoided is False
    assert f.other_state == "preferred"


def test_gather_ignores_health_outside_the_incident_window(factory: Factory) -> None:
    incident = outage_incident(factory, failures=2, a="preferred", b="preferred")
    with bind_correlation_id("corr-test"), factory.begin() as session:  # a routed event two hours old: both avoided
        pid = create_payment(session, amount_minor=900, currency="USD", description=None)
        session.execute(
            sa.insert(PaymentEvent).values(
                payment_id=pid,
                seq=2,
                attempt_no=1,
                type="payment.routed",
                processor="A",
                reason="initial",
                correlation_id="seed",
                data={"health": health("avoided", "avoided")},
                occurred_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
    assert gathered(factory, incident).both_avoided is False


def test_gathered_facts_never_carry_a_payment_description(factory: Factory) -> None:
    incident = outage_incident(factory, failures=2)
    seed_failure(factory, "A", "outage")  # its description is the sentinel
    f = gathered(factory, incident)
    assert SENTINEL not in json.dumps(facts_inputs(f), default=str)
    assert "description" not in json.dumps(facts_inputs(f), default=str)


def test_a_manual_incident_without_a_processor_has_empty_evidence(factory: Factory) -> None:
    f = gathered(factory, make_incident(factory))
    assert (f.processor, f.linked_count, f.events, f.both_avoided, f.redrivable) == (None, 0, [], False, 0)


# --- the recommendation rules -----------------------------------------------------------------------------------


def test_rule_1_a_detected_incident_is_triaged() -> None:
    choice = choose(facts(status="detected"), "SEV2")
    assert choice.kind == "triage_incident"


def triaged(**changes: object):  # noqa: ANN201
    return facts(**{"status": "triaged", "other_state": "preferred", **changes})


def test_rule_2_hold_when_triaged_names_a_processor_and_the_other_is_preferred() -> None:
    choice = choose(triaged(), "SEV2")
    assert (choice.kind, choice.params) == ("hold_processor", {"processor": "A", "minutes": 10})
    assert choose(triaged(), "SEV1").kind == "hold_processor"


@pytest.mark.parametrize(
    "changes",
    [
        {"other_state": "avoided"},
        {"other_state": "unknown"},
        {"other_state": None},
        {"processor": None},
    ],
)
def test_rule_2_does_not_hold_when_a_condition_fails(changes: dict[str, object]) -> None:
    assert choose(triaged(redrivable=0, **changes), "SEV2").kind is None


def test_rule_2_needs_recovery_unrecorded_and_severity_sev1_or_sev2() -> None:
    assert choose(triaged(recovery_recorded=True, recovered_at=datetime.now(UTC)), "SEV2").kind == "resolve_incident"
    assert choose(triaged(redrivable=0), "SEV3").kind is None


def test_rule_3_redrive_comes_after_the_hold_and_before_resolve() -> None:
    other_avoided = triaged(other_state="avoided", redrivable=4)
    choice = choose(other_avoided, "SEV2")
    assert choice.kind == "redrive_payments"
    both = triaged(redrivable=4, recovery_recorded=True, recovered_at=datetime.now(UTC))
    assert choose(both, "SEV2").kind == "redrive_payments"  # rule 3 beats rule 4


def test_rule_4_resolve_when_recovery_is_recorded_and_nothing_can_be_redriven() -> None:
    f = triaged(redrivable=0, recovery_recorded=True, recovered_at=datetime.now(UTC))
    assert choose(f, "SEV3").kind == "resolve_incident"


def test_no_rule_applies_to_a_resolved_incident_or_a_quiet_triaged_one() -> None:
    assert choose(facts(status="resolved"), "SEV2").kind is None
    quiet = choose(triaged(other_state=None), "SEV3")
    assert quiet.kind is None and quiet.rationale


CLASSIFIED = ClassifyResult("outage", "SEV2", "rules", None, "model_unreachable", "Rules reasoning.", "high", {})


def test_write_recommendation_creates_one_pending_action_and_a_recommend_step(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    f = gathered(factory, incident, run_id)
    now = datetime.now(UTC)
    with factory.begin() as session:
        action_id = write_recommendation(session, run_id, 1, f, CLASSIFIED, now, 7)
    (action,) = actions(factory, run_id)
    assert action["id"] == action_id
    assert (action["kind"], action["status"], action["confidence"]) == ("triage_incident", "pending", "high")
    assert action["expires_at"] - action["proposed_at"] == timedelta(minutes=30)
    (step,) = run_steps(factory, run_id)
    assert (step["kind"], step["source"], step["confidence"], step["duration_ms"]) == ("recommend", "rules", "high", 7)
    assert step["output"]["action"] == "triage_incident" and step["output"]["action_id"] == str(action_id)
    assert step["rationale"]


def test_a_hold_carries_its_processor_and_minutes(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id = make_run(factory, incident)
    f = gathered(factory, incident, run_id)
    with factory.begin() as session:
        write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    (action,) = actions(factory, run_id)
    assert (action["kind"], action["params"]) == ("hold_processor", {"processor": "A", "minutes": 10})


def test_an_existing_pending_action_is_reused_not_doubled(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    existing = make_action(factory, run_id)
    f = gathered(factory, incident, run_id)
    with factory.begin() as session:
        action_id = write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    assert action_id == existing
    assert len(actions(factory, run_id)) == 1
    assert run_steps(factory, run_id)[0]["output"]["reused"] is True


def test_no_applicable_rule_writes_a_note_step_and_no_action(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="avoided", failures=3)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        # triaged, both avoided (no hold); the 3 payments are final, so nothing can be re-driven
        finalize_payments(session)
    f = gathered(factory, incident, run_id)
    with factory.begin() as session:
        assert write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1) is None
    assert actions(factory, run_id) == []
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "note" and step["rationale"]


def test_the_recommend_write_is_refused_for_an_abandoned_attempt(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_runs SET attempt = 2 WHERE id = :r"), {"r": run_id})
    f = gathered(factory, incident, run_id)
    with pytest.raises(StaleAttemptError), factory.begin() as session:
        write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    assert actions(factory, run_id) == []


# --- REL-71: holds and failover in the facts ---------------------------------------------------------------------


def test_gather_reports_an_active_hold_and_payments_routed_to_the_other_processor(factory: Factory) -> None:
    from tests.agent.helpers import make_hold
    from tests.incidents.helpers import rescue as rescued

    incident = outage_incident(factory, failures=3, a="avoided", b="preferred")
    with factory() as session:
        pid = session.execute(sa.text("SELECT payment_id FROM incident_payments LIMIT 1")).scalar_one()
    run_id = make_run(factory, incident)
    before = gathered(factory, incident, run_id)
    assert before.hold_active is False and before.routed_other == 0
    rescued(factory, pid)  # a payment routed to B (failover)
    make_hold(factory, "B")
    f = gathered(factory, incident, run_id)
    assert f.hold_active is True and f.routed_other == 1
    with factory.begin() as session:
        session.execute(
            sa.text(
                "UPDATE routing_holds SET ends_at = now() - interval '1 second',"
                " starts_at = now() - interval '2 seconds'"
            )
        )
    assert gathered(factory, incident, run_id).hold_active is False


def test_rule_2_does_not_hold_while_a_hold_is_active() -> None:
    f = facts(status="triaged", other_state="preferred", hold_active=True, redrivable=0)
    assert choose(f, "SEV2").kind is None
    assert choose(facts(status="triaged", other_state="preferred", hold_active=True, redrivable=2), "SEV2").kind == (
        "redrive_payments"
    )


# --- after a rejection (REL-72): the same action kind is not recommended again for 30 minutes -------------------------


def rejected_hold(**changes: object):  # noqa: ANN201
    """Triaged facts where a person rejected the hold at NOW; `as_of` is how long after."""
    minutes = changes.pop("minutes", 5)
    return triaged(rejected={"hold_processor": NOW}, as_of=NOW + timedelta(minutes=int(minutes)), **changes)  # type: ignore[arg-type]


def test_a_rejected_hold_is_not_recommended_again_inside_the_window_and_the_rationale_says_so() -> None:
    choice = choose(rejected_hold(redrivable=0), "SEV2")
    assert choice.kind is None
    assert "hold_processor" in choice.rationale and "rejected" in choice.rationale
    assert "30 minutes" in choice.rationale


def test_a_rejected_hold_lets_the_next_rule_apply_and_says_what_was_skipped() -> None:
    choice = choose(rejected_hold(redrivable=4), "SEV2")
    assert choice.kind == "redrive_payments"
    assert choice.skipped == ["hold_processor"]
    assert "hold_processor" in choice.note and "rejected" in choice.note


def test_a_rejected_hold_is_recommended_again_once_the_window_has_passed() -> None:
    assert choose(rejected_hold(minutes=31), "SEV2").kind == "hold_processor"
    assert choose(rejected_hold(minutes=30), "SEV2").kind == "hold_processor"


def test_only_the_rejected_kind_is_held_back() -> None:
    other = triaged(rejected={"redrive_payments": NOW}, as_of=NOW + timedelta(minutes=1), redrivable=4)
    assert choose(other, "SEV2").kind == "hold_processor"


def test_gather_reports_the_latest_rejection_per_kind(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id = make_run(factory, incident)
    for kind, minutes_ago in (("hold_processor", 20), ("hold_processor", 5), ("redrive_payments", 3)):
        action = make_action(factory, run_id, "rejected", kind)
        with factory.begin() as session:
            session.execute(
                sa.text("UPDATE agent_actions SET decided_at = now() - make_interval(mins => :m) WHERE id = :i"),
                {"m": minutes_ago, "i": action},
            )
    make_action(factory, run_id, "pending", "triage_incident")  # not a rejection
    f = gathered(factory, incident, run_id)
    assert set(f.rejected) == {"hold_processor", "redrive_payments"}
    assert timedelta(minutes=4) < f.as_of - f.rejected["hold_processor"] < timedelta(minutes=6)


def test_the_agent_does_not_re_propose_a_rejected_hold_and_the_step_says_why(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id = make_run(factory, incident)
    rejected = make_action(factory, run_id, "rejected", "hold_processor", {"processor": "A", "minutes": 10})
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_actions SET decided_at = now() WHERE id = :i"), {"i": rejected})
    f = gathered(factory, incident, run_id)
    with factory.begin() as session:
        write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    kinds = [a["kind"] for a in actions(factory, run_id) if a["status"] == "pending"]
    assert "hold_processor" not in kinds
    steps = run_steps(factory, run_id)
    assert "rejected" in " ".join(s["rationale"] for s in steps)


# --- after a person lifts a hold (REL-77): it counts like a rejection ------------------------------------------------


def lifted_hold_run(factory: Factory, lifted_by: str = "console", minutes_ago: int = 1) -> tuple[uuid.UUID, uuid.UUID]:
    """A triaged incident whose run's approved hold was lifted `minutes_ago` minutes ago; recovery is not recorded."""
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id = make_run(factory, incident)
    action = make_action(factory, run_id, "executed", "hold_processor", {"processor": "A", "minutes": 10})
    hold = make_hold(factory, "A", minutes=10, started_minutes_ago=minutes_ago + 1, lifted=True, action_id=action)
    with factory.begin() as session:
        session.execute(
            sa.text(
                "UPDATE routing_holds SET lifted_at = now() - make_interval(mins => :m), lifted_by = :by WHERE id = :h"
            ),
            {"m": minutes_ago, "by": lifted_by, "h": hold},
        )
    return incident, run_id


def lifted_hold(**changes: object):  # noqa: ANN201
    """Triaged facts where a person lifted the hold at NOW; `as_of` is how long after."""
    minutes = changes.pop("minutes", 5)
    return triaged(lifted={"hold_processor": NOW}, as_of=NOW + timedelta(minutes=int(minutes)), **changes)  # type: ignore[arg-type]


def test_a_lifted_hold_is_not_recommended_again_inside_the_window_and_the_note_names_the_lift() -> None:
    choice = choose(lifted_hold(redrivable=0), "SEV2")
    assert choice.kind is None
    assert "lifted" in choice.rationale and "hold_processor" in choice.rationale and "30 minutes" in choice.rationale
    assert "rejected" not in choice.rationale


def test_a_lifted_hold_lets_the_next_rule_apply_and_says_so() -> None:
    choice = choose(lifted_hold(redrivable=4), "SEV2")
    assert (choice.kind, choice.skipped) == ("redrive_payments", ["hold_processor"])
    assert "lifted" in choice.note


def test_a_lifted_hold_is_recommended_again_after_the_window() -> None:
    assert choose(lifted_hold(minutes=30), "SEV2").kind == "hold_processor"
    assert choose(lifted_hold(minutes=29), "SEV2").kind is None


def test_gather_reports_a_hold_lifted_by_a_person(factory: Factory) -> None:
    incident, run_id = lifted_hold_run(factory)
    f = gathered(factory, incident, run_id)
    assert timedelta(minutes=0) < f.as_of - f.lifted["hold_processor"] < timedelta(minutes=2)


@pytest.mark.parametrize("by", ["expired", "incident_resolved"])
def test_gather_ignores_a_hold_that_ended_by_expiry_or_with_the_incident(factory: Factory, by: str) -> None:
    incident, run_id = lifted_hold_run(factory, by)
    assert gathered(factory, incident, run_id).lifted == {}


def test_a_hold_lifted_by_a_person_that_this_run_did_not_create_does_not_block(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    make_hold(factory, "A", started_minutes_ago=2, lifted=True)  # no action of the run behind it
    assert gathered(factory, incident).lifted == {}


def test_the_rel_74_loop_a_lifted_hold_is_not_proposed_again_poll_after_poll(factory: Factory) -> None:
    incident, run_id = lifted_hold_run(factory)
    with factory.begin() as session:
        finalize_payments(session)  # nothing left to re-drive, so only the hold rule could propose anything
    for _ in range(8):  # REL-74: the agent re-proposed the hold 27 times in about 70 seconds
        f = gathered(factory, incident, run_id)
        with factory.begin() as session:
            write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    pending = [a for a in actions(factory, run_id) if a["status"] == "pending"]
    assert pending == []
    assert [a["kind"] for a in actions(factory, run_id)] == ["hold_processor"]  # only the executed original
    notes = [s for s in run_steps(factory, run_id) if s["kind"] == "note"]
    assert len(notes) == 8 and all("lifted" in s["rationale"] for s in notes)
    assert all(s["output"]["skipped_rejected"] == ["hold_processor"] for s in notes)


def test_a_hold_that_ended_by_expiry_does_not_block_a_new_proposal(factory: Factory) -> None:
    incident, run_id = lifted_hold_run(factory, "expired")
    f = gathered(factory, incident, run_id)
    with factory.begin() as session:
        write_recommendation(session, run_id, 1, f, CLASSIFIED, datetime.now(UTC), 1)
    assert [a["kind"] for a in actions(factory, run_id) if a["status"] == "pending"] == ["hold_processor"]
