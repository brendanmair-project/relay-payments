"""REL-69: migration 0009 up and down, every CHECK, the unique run per incident, append-only steps and cascades."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, inspect, text

from tests.db.conftest import alembic_config, rejected

TABLES = {"agent_runs", "agent_steps", "agent_actions"}
TZ = "timestamp with time zone"


def incident(conn: Connection, processor: str | None = None) -> uuid.UUID:
    new = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO incidents (id, processor, source, status, title, opened_at)"
            " VALUES (:i, :p, 'manual', 'detected', 't', now())"
        ),
        {"i": new, "p": processor},
    )
    return new


def run(conn: Connection, incident_id: uuid.UUID, status: str = "running") -> uuid.UUID:
    new = uuid.uuid4()
    final = status in ("completed", "failed")
    conn.execute(
        text(
            "INSERT INTO agent_runs (id, incident_id, status, finished_at)"
            " VALUES (:i, :inc, :s, CASE WHEN :f THEN now() END)"
        ),
        {"i": new, "inc": incident_id, "s": status, "f": final},
    )
    return new


STEP = (
    "INSERT INTO agent_steps (run_id, seq, attempt, kind, rationale, source, model, duration_ms)"
    " VALUES (:r, :seq, 1, :kind, 'why', :source, :model, :ms)"
)


def step(conn: Connection, run_id: uuid.UUID, seq: int = 1) -> None:
    conn.execute(text(STEP), {"r": run_id, "seq": seq, "kind": "detect", "source": "rules", "model": None, "ms": 0})


def columns(conn: Connection, table: str) -> dict[str, tuple[str, str]]:
    rows = conn.execute(
        text("SELECT column_name, data_type, is_nullable FROM information_schema.columns WHERE table_name = :t"),
        {"t": table},
    ).all()
    return {r[0]: (r[1], r[2]) for r in rows}


def test_migration_0009_downgrades_and_upgrades(engine: Engine) -> None:
    config = alembic_config()
    try:
        command.downgrade(config, "0008")
        assert not TABLES & set(inspect(engine).get_table_names())
        with engine.connect() as c:
            left = c.execute(text("SELECT proname FROM pg_proc WHERE proname = 'agent_steps_append_only'")).all()
        assert left == []
    finally:
        command.upgrade(config, "head")
    assert set(inspect(engine).get_table_names()) >= TABLES


def test_columns(conn: Connection) -> None:
    assert columns(conn, "agent_runs") == {
        "id": ("uuid", "NO"),
        "incident_id": ("uuid", "NO"),
        "status": ("text", "NO"),
        "attempt": ("integer", "NO"),
        "lease_expires_at": (TZ, "YES"),
        "severity": ("text", "YES"),
        "cause": ("text", "YES"),
        "confidence": ("text", "YES"),
        "started_at": (TZ, "NO"),
        "finished_at": (TZ, "YES"),
    }
    assert columns(conn, "agent_steps") == {
        "id": ("bigint", "NO"),
        "run_id": ("uuid", "NO"),
        "seq": ("integer", "NO"),
        "attempt": ("integer", "NO"),
        "kind": ("text", "NO"),
        "inputs": ("jsonb", "NO"),
        "output": ("jsonb", "NO"),
        "rationale": ("text", "NO"),
        "source": ("text", "NO"),
        "model": ("text", "YES"),
        "fallback_reason": ("text", "YES"),
        "confidence": ("text", "YES"),
        "duration_ms": ("integer", "NO"),
        "created_at": (TZ, "NO"),
    }
    assert columns(conn, "agent_actions") == {
        "id": ("uuid", "NO"),
        "run_id": ("uuid", "NO"),
        "kind": ("text", "NO"),
        "params": ("jsonb", "NO"),
        "status": ("text", "NO"),
        "rationale": ("text", "NO"),
        "confidence": ("text", "NO"),
        "proposed_at": (TZ, "NO"),
        "expires_at": (TZ, "NO"),
        "decided_at": (TZ, "YES"),
        "decided_by": ("text", "YES"),
        "decision_reason": ("text", "YES"),
        "executed_at": (TZ, "YES"),
        "result": ("jsonb", "YES"),
        "model_wording": ("text", "YES"),
    }


def test_at_most_one_run_per_incident(conn: Connection) -> None:
    inc = incident(conn)
    run(conn, inc)
    assert rejected(
        conn, "INSERT INTO agent_runs (id, incident_id, status) VALUES (gen_random_uuid(), :i, 'running')", {"i": inc}
    )


@pytest.mark.parametrize(
    "values",
    [
        "status = 'paused'",
        "attempt = 0",
        "severity = 'SEV4'",
        "cause = 'unknown'",
        "confidence = 'certain'",
        "finished_at = NULL, status = 'completed'",  # final without finished_at
        "finished_at = now()",  # running with finished_at
    ],
)
def test_run_checks(conn: Connection, values: str) -> None:
    run_id = run(conn, incident(conn))
    assert rejected(conn, f"UPDATE agent_runs SET {values} WHERE id = :i", {"i": run_id})  # noqa: S608


def test_run_final_states_need_finished_at_and_accept_it(conn: Connection) -> None:
    run_id = run(conn, incident(conn), "completed")
    conn.execute(text("UPDATE agent_runs SET status = 'failed' WHERE id = :i"), {"i": run_id})
    assert rejected(conn, "UPDATE agent_runs SET status = 'waiting' WHERE id = :i", {"i": run_id})


def test_run_requires_an_existing_incident(conn: Connection) -> None:
    assert rejected(
        conn,
        "INSERT INTO agent_runs (id, incident_id, status) VALUES (gen_random_uuid(), gen_random_uuid(), 'running')",
    )


def test_step_seq_is_unique_per_run(conn: Connection) -> None:
    first = run(conn, incident(conn, "A"))
    second = run(conn, incident(conn, "B"))
    step(conn, first, 1)
    step(conn, second, 1)
    assert rejected(conn, STEP, {"r": first, "seq": 1, "kind": "note", "source": "rules", "model": None, "ms": 0})


@pytest.mark.parametrize(
    "params",
    [
        {"kind": "bogus"},
        {"source": "magic"},
        {"source": "model", "model": None},
        {"source": "rules", "model": "granite"},
        {"ms": -1},
    ],
)
def test_step_checks(conn: Connection, params: dict[str, object]) -> None:
    run_id = run(conn, incident(conn))
    base: dict[str, object] = {"r": run_id, "seq": 1, "kind": "note", "source": "rules", "model": None, "ms": 0}
    assert rejected(conn, STEP, {**base, **params})


def test_steps_are_append_only(conn: Connection) -> None:
    run_id = run(conn, incident(conn))
    step(conn, run_id)
    assert rejected(conn, "UPDATE agent_steps SET rationale = 'changed' WHERE run_id = :r", {"r": run_id})
    assert rejected(conn, "DELETE FROM agent_steps WHERE run_id = :r", {"r": run_id})
    assert conn.execute(text("SELECT count(*) FROM agent_steps")).scalar_one() == 1


def test_deleting_a_run_cascades_to_its_steps_and_actions(conn: Connection) -> None:
    run_id = run(conn, incident(conn))
    step(conn, run_id)
    conn.execute(
        text(
            "INSERT INTO agent_actions (id, run_id, kind, status, rationale, confidence, expires_at)"
            " VALUES (gen_random_uuid(), :r, 'triage_incident', 'executed', 'x', 'high', now())"
        ),
        {"r": run_id},
    )
    conn.execute(text("DELETE FROM agent_runs WHERE id = :r"), {"r": run_id})
    assert conn.execute(text("SELECT count(*) FROM agent_steps")).scalar_one() == 0
    assert conn.execute(text("SELECT count(*) FROM agent_actions")).scalar_one() == 0


def test_deleting_an_incident_cascades_to_its_run_and_steps(conn: Connection) -> None:
    inc = incident(conn)
    step(conn, run(conn, inc))
    conn.execute(text("DELETE FROM incidents WHERE id = :i"), {"i": inc})
    assert conn.execute(text("SELECT count(*) FROM agent_runs")).scalar_one() == 0
    assert conn.execute(text("SELECT count(*) FROM agent_steps")).scalar_one() == 0


ACTION = (
    "INSERT INTO agent_actions (id, run_id, kind, status, rationale, confidence, expires_at)"
    " VALUES (gen_random_uuid(), :r, :kind, :status, 'x', :conf, now())"
)


@pytest.mark.parametrize(
    "params",
    [{"kind": "wipe_database"}, {"status": "approved"}, {"conf": "certain"}],
)
def test_action_checks(conn: Connection, params: dict[str, object]) -> None:
    run_id = run(conn, incident(conn))
    base: dict[str, object] = {"r": run_id, "kind": "triage_incident", "status": "pending", "conf": "high"}
    assert rejected(conn, ACTION, {**base, **params})


def test_one_pending_action_per_run_but_many_final_ones(conn: Connection) -> None:
    run_id = run(conn, incident(conn))
    base: dict[str, object] = {"r": run_id, "kind": "triage_incident", "conf": "high"}
    conn.execute(text(ACTION), {**base, "status": "executed"})
    conn.execute(text(ACTION), {**base, "status": "rejected"})
    conn.execute(text(ACTION), {**base, "status": "pending"})
    assert rejected(conn, ACTION, {**base, "status": "pending"})
    other = run(conn, incident(conn, "A"))
    conn.execute(text(ACTION), {**base, "r": other, "status": "pending"})
