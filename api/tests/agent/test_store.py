"""REL-69: the run store (create once per incident, append-only ordered steps, retention) on real incident rows."""

import threading
import uuid
from datetime import timedelta

import pytest
import sqlalchemy as sa

from app.agent.store import RunNotFoundError, StaleAttemptError, append_step, create_run_if_absent, purge_old_runs
from tests.agent.helpers import NOW, Factory, make_incident, make_run, row


def test_create_run_if_absent_creates_one_run_in_running(factory: Factory) -> None:
    incident = make_incident(factory)
    with factory.begin() as session:
        run_id = create_run_if_absent(session, incident)
        assert run_id is not None
        again = create_run_if_absent(session, incident)
    assert again is None
    assert row(factory, "SELECT count(*) FROM agent_runs") == 1
    assert row(factory, "SELECT status FROM agent_runs") == "running"
    assert row(factory, "SELECT attempt FROM agent_runs") == 1
    assert row(factory, "SELECT finished_at IS NULL FROM agent_runs") is True


def test_concurrent_create_for_the_same_incident_yields_exactly_one_run(factory: Factory) -> None:
    incident = make_incident(factory)
    barrier = threading.Barrier(2)
    results: list[uuid.UUID | None] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with factory.begin() as session:
                barrier.wait(timeout=10)
                results.append(create_run_if_absent(session, incident))
        except BaseException as exc:  # noqa: BLE001 - reported through the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert errors == []
    assert sorted(r is None for r in results) == [False, True]
    assert row(factory, "SELECT count(*) FROM agent_runs") == 1


def test_append_step_allocates_increasing_seq_per_run(factory: Factory) -> None:
    first = make_run(factory, make_incident(factory, "A"))
    second = make_run(factory, make_incident(factory, "B"))
    with factory.begin() as session:
        seqs = [append_step(session, first, 1, "detect", rationale="r") for _ in range(3)]
        other = append_step(session, second, 1, "detect", rationale="r")
    assert seqs == [1, 2, 3]
    assert other == 1


def test_append_step_stores_the_fields(factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    with factory.begin() as session:
        append_step(
            session,
            run_id,
            1,
            "classify",
            rationale="cause outage",
            source="model",
            model="granite3.3:2b",
            inputs={"a": 1},
            output={"cause": "outage"},
            confidence="high",
            duration_ms=12,
        )
        append_step(session, run_id, 1, "note", rationale="plain")
    with factory() as session:
        rows = session.execute(
            sa.text(
                "SELECT seq, kind, source, model, inputs, output, confidence, duration_ms FROM agent_steps ORDER BY seq"
            )
        ).all()
    assert tuple(rows[0]) == (1, "classify", "model", "granite3.3:2b", {"a": 1}, {"cause": "outage"}, "high", 12)
    assert tuple(rows[1]) == (2, "note", "rules", None, {}, {}, None, 0)


def test_a_stale_attempt_never_writes(factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    with factory.begin() as session:
        session.execute(sa.text("UPDATE agent_runs SET attempt = 2 WHERE id = :i"), {"i": run_id})
    with pytest.raises(StaleAttemptError), factory.begin() as session:
        append_step(session, run_id, 1, "detect", rationale="old attempt")
    assert row(factory, "SELECT count(*) FROM agent_steps") == 0
    with factory.begin() as session:
        assert append_step(session, run_id, 2, "detect", rationale="current") == 1


def test_a_step_for_a_run_that_no_longer_exists_is_refused(factory: Factory) -> None:
    with pytest.raises(RunNotFoundError), factory.begin() as session:
        append_step(session, uuid.uuid4(), 1, "detect", rationale="gone")


def test_concurrent_appends_get_distinct_seqs(factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=10)
            for _ in range(5):
                with factory.begin() as session:
                    append_step(session, run_id, 1, "note", rationale="x")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    with factory() as session:
        seqs = list(session.execute(sa.text("SELECT seq FROM agent_steps ORDER BY seq")).scalars())
    assert seqs == list(range(1, 21))


def test_purge_keeps_running_unresolved_and_recent_runs_and_deletes_old_finished_ones(factory: Factory) -> None:
    old = NOW - timedelta(days=40)
    recent = NOW - timedelta(days=5)
    # Eligible: a resolved incident whose run finished before the cutoff.
    gone = make_run(factory, make_incident(factory, None, "resolved"), "completed", old, old)
    with factory.begin() as session:
        append_step(session, gone, 1, "detect", rationale="r")
    # Kept: old but still running; finished recently; finished long ago but the incident is not resolved.
    running = make_run(factory, make_incident(factory, None, "resolved"), "running", old)
    fresh = make_run(factory, make_incident(factory, None, "resolved"), "completed", recent, recent)
    unresolved = make_run(factory, make_incident(factory, "A", "triaged"), "failed", old, old)
    with factory.begin() as session:
        removed = purge_old_runs(session, NOW, 30)
    assert removed == 1
    with factory() as session:
        left = set(session.execute(sa.text("SELECT id FROM agent_runs")).scalars())
    assert left == {running, fresh, unresolved}
    assert row(factory, "SELECT count(*) FROM agent_steps") == 0  # removed by the cascade, trigger notwithstanding
