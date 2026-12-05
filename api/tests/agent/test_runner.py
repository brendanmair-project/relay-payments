"""REL-70: the agent loop on real rows: one run per incident, crash recovery, expiry, completion, the model paths."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from app.agent.runner import AgentConfig, AgentRunner
from app.agent.store import StaleAttemptError, append_step
from tests.agent.helpers import (
    Factory,
    FakeModel,
    actions,
    finalize_payments,
    make_action,
    make_incident,
    make_run,
    outage_incident,
    row,
    run_steps,
    the_run,
)
from tests.incidents.helpers import SENTINEL, seed_failure

GOOD = {"cause": "outage", "severity": "SEV2", "reasoning": "Every failure was an outage on Processor A."}
CONFIG = AgentConfig(poll_seconds=0.1, recheck_seconds=30, lease_seconds=60)


def runner(factory: Factory, model: FakeModel | None = None, clock=None) -> AgentRunner:  # noqa: ANN001
    kwargs = {"clock": clock} if clock else {}
    return AgentRunner(factory, model if model is not None else FakeModel(GOOD), CONFIG, **kwargs)


def expire_lease(factory: Factory, run_id: uuid.UUID) -> None:
    with factory.begin() as session:
        session.execute(
            sa.text("UPDATE agent_runs SET lease_expires_at = now() - interval '1 minute' WHERE id = :r"), {"r": run_id}
        )


# --- a full run -----------------------------------------------------------------------------------------------


def test_a_new_incident_gets_a_run_with_the_four_steps_in_order(factory: Factory) -> None:
    incident = outage_incident(factory)
    runner(factory).tick()
    run = the_run(factory, incident)
    steps = run_steps(factory, run["id"])
    assert [s["kind"] for s in steps] == ["detect", "gather", "classify", "recommend"]
    assert [s["seq"] for s in steps] == [1, 2, 3, 4]
    assert {s["attempt"] for s in steps} == {1}
    for step in steps:
        assert step["rationale"] and step["inputs"] and step["output"]
        assert step["source"] in ("rules", "model") and step["duration_ms"] >= 0
    classify = steps[2]
    assert (classify["source"], classify["model"], classify["confidence"]) == ("model", "fake-model", "high")
    assert classify["output"]["severity"] == "SEV2" and classify["inputs"]["confidence"]["agreement"] == "agree"
    assert (run["status"], run["severity"], run["cause"], run["confidence"]) == ("waiting", "SEV2", "outage", "high")
    assert run["lease_expires_at"] is None
    (action,) = actions(factory, run["id"])
    assert (action["kind"], action["status"]) == ("triage_incident", "pending")


def test_with_the_model_down_the_run_completes_on_rules(factory: Factory) -> None:
    incident = outage_incident(factory)
    runner(factory, FakeModel(raises="model_unreachable")).tick()
    run = the_run(factory, incident)
    steps = run_steps(factory, run["id"])
    assert [s["kind"] for s in steps] == ["detect", "gather", "classify", "recommend"]
    assert all(s["source"] == "rules" and s["model"] is None for s in steps)
    assert steps[2]["fallback_reason"] == "model_unreachable"
    assert run["status"] == "waiting" and run["severity"] == "SEV2"


def test_a_model_that_disagrees_is_replaced_by_the_rules_with_the_reason(factory: Factory) -> None:
    incident = outage_incident(factory)
    runner(factory, FakeModel({**GOOD, "severity": "SEV1"})).tick()
    step = run_steps(factory, the_run(factory, incident)["id"])[2]
    assert (step["source"], step["fallback_reason"], step["output"]["severity"]) == (
        "rules",
        "severity_mismatch",
        "SEV2",
    )


def test_a_triaged_incident_gets_a_hold_recommendation(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    runner(factory).tick()
    (action,) = actions(factory, the_run(factory, incident)["id"])
    assert (action["kind"], action["params"]) == ("hold_processor", {"processor": "A", "minutes": 10})


def test_the_model_never_receives_a_payment_description_or_id(factory: Factory) -> None:
    outage_incident(factory)
    model = FakeModel(GOOD)
    runner(factory, model).tick()
    assert len(model.prompts) == 1
    assert SENTINEL not in model.prompts[0] and "description" not in model.prompts[0].lower()
    with factory() as session:
        for (pid,) in session.execute(sa.text("SELECT id FROM payments")).all():
            assert str(pid) not in model.prompts[0]


def test_the_model_is_called_with_no_transaction_open(factory: Factory, engine: sa.engine.Engine) -> None:
    outage_incident(factory)
    idle_in_transaction: list[int] = []

    def inspect() -> None:
        with engine.connect() as connection:
            count = connection.execute(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'"
                )
            ).scalar_one()
        idle_in_transaction.append(int(count))

    runner(factory, FakeModel(GOOD, on_call=inspect)).tick()
    assert idle_in_transaction == [0]


# --- one run per incident ----------------------------------------------------------------------------------------


def test_a_repeated_poll_never_starts_a_second_run(factory: Factory) -> None:
    incident = outage_incident(factory)
    r = runner(factory)
    r.tick()
    r.tick()
    r.start_runs()
    assert row(factory, "SELECT count(*) FROM agent_runs WHERE incident_id = :i", i=incident) == 1
    assert [s["kind"] for s in run_steps(factory, the_run(factory, incident)["id"])] == [
        "detect",
        "gather",
        "classify",
        "recommend",
    ]


def test_two_runners_polling_at_once_start_and_work_one_run(factory: Factory) -> None:
    incident = outage_incident(factory)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def poll() -> None:
        try:
            barrier.wait(timeout=10)
            runner(factory).tick()
        except BaseException as exc:  # noqa: BLE001 - reported through the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=poll) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors
    assert row(factory, "SELECT count(*) FROM agent_runs") == 1
    run = the_run(factory, incident)
    assert [s["kind"] for s in run_steps(factory, run["id"])] == ["detect", "gather", "classify", "recommend"]
    assert len(actions(factory, run["id"])) == 1


def test_a_resolved_incident_never_gets_a_run(factory: Factory) -> None:
    make_incident(factory, status="resolved")
    runner(factory).tick()
    assert row(factory, "SELECT count(*) FROM agent_runs") == 0


def test_every_unresolved_incident_gets_a_run_including_manual_ones(factory: Factory) -> None:
    incident = make_incident(factory)  # manual, no processor
    model = FakeModel(GOOD)
    runner(factory, model).tick()
    run = the_run(factory, incident)
    assert run["status"] == "waiting" and run["severity"] == "SEV3" and run["cause"] == "none"
    assert model.prompts == []  # nothing to ask the model about


# --- crash recovery ----------------------------------------------------------------------------------------------


def test_a_run_with_an_expired_lease_is_reclaimed_with_the_next_attempt(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        append_step(session, run_id, 1, "detect", rationale="started")  # the crashed attempt got this far
        session.execute(
            sa.text("UPDATE agent_runs SET lease_expires_at = now() - interval '1 minute' WHERE id = :r"), {"r": run_id}
        )
    runner(factory).tick()
    run = the_run(factory, incident)
    assert run["attempt"] == 2 and run["status"] == "waiting"
    steps = run_steps(factory, run_id)
    assert [(s["attempt"], s["kind"]) for s in steps] == [
        (1, "detect"),
        (2, "detect"),
        (2, "gather"),
        (2, "classify"),
        (2, "recommend"),
    ]
    with pytest.raises(StaleAttemptError), factory.begin() as session:
        append_step(session, run_id, 1, "note", rationale="late result of the abandoned attempt")
    assert len(run_steps(factory, run_id)) == 5


def test_a_leased_run_is_left_alone_until_its_lease_expires(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_runs SET lease_expires_at = now() + interval '1 minute'"))
    runner(factory).tick()
    assert the_run(factory, incident)["attempt"] == 1 and run_steps(factory, run_id) == []


def test_a_result_from_an_abandoned_attempt_is_dropped_quietly(factory: Factory, engine: sa.engine.Engine) -> None:
    incident = outage_incident(factory)

    def another_runner_takes_over() -> None:  # during the model call, the lease is lost and the attempt moves on
        with engine.begin() as connection:
            connection.execute(sa.text("UPDATE agent_runs SET attempt = attempt + 1"))

    runner(factory, FakeModel(GOOD, on_call=another_runner_takes_over)).start_runs()
    runner(factory, FakeModel(GOOD, on_call=another_runner_takes_over)).work_claimable()
    run = the_run(factory, incident)
    kinds = [s["kind"] for s in run_steps(factory, run["id"])]
    assert "classify" not in kinds and "recommend" not in kinds
    assert run["attempt"] == 2 and run["status"] == "running"


def test_a_run_whose_third_attempt_expires_is_failed_with_a_note(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_runs SET attempt = 3 WHERE id = :r"), {"r": run_id})
    expire_lease(factory, run_id)
    runner(factory).tick()
    run = the_run(factory, incident)
    assert (run["status"], run["attempt"]) == ("failed", 3)
    assert run["finished_at"] is not None
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "note" and "3" in step["rationale"]


def test_a_second_expiry_still_gets_a_third_attempt(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_runs SET attempt = 2 WHERE id = :r"), {"r": run_id})
    expire_lease(factory, run_id)
    runner(factory).tick()
    assert (the_run(factory, incident)["attempt"], the_run(factory, incident)["status"]) == (3, "waiting")


def test_a_demo_reset_during_a_run_ends_the_attempt_quietly(factory: Factory, engine: sa.engine.Engine) -> None:
    outage_incident(factory)

    def reset() -> None:
        with engine.begin() as connection:
            connection.execute(sa.text("TRUNCATE incidents CASCADE"))

    r = runner(factory, FakeModel(GOOD, on_call=reset))
    r.tick()  # must not raise
    assert row(factory, "SELECT count(*) FROM agent_runs") == 0


# --- expiry, completion and re-checks ------------------------------------------------------------------------------


def test_a_pending_action_past_its_expiry_is_expired_and_the_run_returns_to_running(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, status="waiting")
    action_id = make_action(factory, run_id)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_actions SET expires_at = now() - interval '1 second'"))
    assert runner(factory).expire_actions() == 1
    assert row(factory, "SELECT status FROM agent_actions WHERE id = :a", a=action_id) == "expired"
    assert the_run(factory, incident)["status"] == "running"
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "decision" and "expired" in step["rationale"]


def test_an_unexpired_pending_action_is_left_alone(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, status="waiting")
    make_action(factory, run_id)
    assert runner(factory).expire_actions() == 0
    assert the_run(factory, incident)["status"] == "waiting"


def test_after_expiry_the_agent_evaluates_again_and_proposes_afresh(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, status="waiting")
    make_action(factory, run_id)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_actions SET expires_at = now() - interval '1 second'"))
    runner(factory).tick()
    statuses = sorted(a["status"] for a in actions(factory, run_id))
    assert statuses == ["expired", "pending"]
    assert the_run(factory, incident)["status"] == "waiting"


def test_a_resolved_incident_completes_its_waiting_run_and_expires_the_action(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, status="waiting")
    action_id = make_action(factory, run_id)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE incidents SET status = 'resolved', resolved_at = now()"))
    assert runner(factory).complete_resolved() == 1
    run = the_run(factory, incident)
    assert run["status"] == "completed" and run["finished_at"] is not None and run["lease_expires_at"] is None
    assert row(factory, "SELECT status FROM agent_actions WHERE id = :a", a=action_id) == "expired"
    assert run_steps(factory, run_id)[-1]["kind"] == "note"


def test_a_run_resolved_mid_work_completes_instead_of_waiting(factory: Factory, engine: sa.engine.Engine) -> None:
    incident = outage_incident(factory)

    def resolve() -> None:
        with engine.begin() as connection:
            connection.execute(sa.text("UPDATE incidents SET status = 'resolved', resolved_at = now()"))

    runner(factory, FakeModel(GOOD, on_call=resolve)).tick()
    assert the_run(factory, incident)["status"] == "completed"


def test_a_waiting_run_without_a_pending_action_is_rechecked_after_the_interval(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="avoided", failures=3)
    with factory.begin() as session:
        finalize_payments(session)
    runner(factory).tick()  # triaged, nothing to recommend: a note, then waiting
    run = the_run(factory, incident)
    assert run["status"] == "waiting" and actions(factory, run["id"]) == []
    steps_before = len(run_steps(factory, run["id"]))
    assert run_steps(factory, run["id"])[-1]["kind"] == "note"
    soon = runner(factory, clock=lambda: datetime.now(UTC) + timedelta(seconds=10))
    assert soon.recheck_waiting() == 0
    later = runner(factory, clock=lambda: datetime.now(UTC) + timedelta(seconds=31))
    assert later.recheck_waiting() == 1
    assert the_run(factory, incident)["status"] == "running"
    later.work_claimable()
    run = the_run(factory, incident)
    assert run["status"] == "waiting"
    assert len(run_steps(factory, run["id"])) == steps_before  # an unchanged re-check adds no steps


def test_a_recheck_that_finds_new_evidence_runs_the_steps_again(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="avoided", failures=3, recovered=False)
    with factory.begin() as session:
        finalize_payments(session)
    runner(factory).tick()
    with factory.begin() as session:
        session.execute(sa.text("UPDATE incidents SET recovered_at = now()"))
    later = runner(factory, clock=lambda: datetime.now(UTC) + timedelta(seconds=31))
    later.tick()
    run = the_run(factory, incident)
    (action,) = actions(factory, run["id"])
    assert (action["kind"], action["status"]) == ("resolve_incident", "pending")


def test_a_waiting_run_with_a_pending_action_is_not_rechecked(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, status="waiting")
    make_action(factory, run_id)
    later = runner(factory, clock=lambda: datetime.now(UTC) + timedelta(hours=1))
    assert later.recheck_waiting() == 0
    assert the_run(factory, incident)["status"] == "waiting"


def test_the_hourly_cleanup_deletes_old_finished_runs(factory: Factory) -> None:
    incident = make_incident(factory, status="resolved")
    run_id = make_run(factory, incident, status="completed", finished_at=datetime.now(UTC) - timedelta(days=40))
    seed_failure(factory)  # unrelated rows stay
    later = runner(factory, clock=lambda: datetime.now(UTC) + timedelta(seconds=1))
    later.tick()
    assert row(factory, "SELECT count(*) FROM agent_runs WHERE id = :r", r=run_id) == 0
