"""REL-71: migration 0010: `routing_holds`, the routed reason `held`, and `agent_actions.model_wording`."""

import uuid

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, inspect, text

from tests.db.conftest import PAYMENT_ID, alembic_config, rejected

TZ = "timestamp with time zone"
REASON_CHECK = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_payment_events_reason'"
INSERT = "INSERT INTO routing_holds (id, processor, starts_at, ends_at) VALUES (gen_random_uuid(), {})"


def hold(conn: Connection, processor: str = "A", minutes: int = 10, lifted: bool = False) -> uuid.UUID:
    new = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO routing_holds (id, processor, starts_at, ends_at, lifted_at)"
            " VALUES (:i, :p, now(), now() + make_interval(mins => :m), CASE WHEN :l THEN now() END)"
        ),
        {"i": new, "p": processor, "m": minutes, "l": lifted},
    )
    return new


def test_columns(conn: Connection) -> None:
    rows = conn.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'routing_holds'"
        )
    ).all()
    assert {r[0]: (r[1], r[2]) for r in rows} == {
        "id": ("uuid", "NO"),
        "processor": ("text", "NO"),
        "starts_at": (TZ, "NO"),
        "ends_at": (TZ, "NO"),
        "lifted_at": (TZ, "YES"),
        "lifted_by": ("text", "YES"),
        "action_id": ("uuid", "YES"),
        "created_at": (TZ, "NO"),
    }
    wording = conn.execute(
        text(
            "SELECT data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'agent_actions' AND column_name = 'model_wording'"
        )
    ).one()
    assert tuple(wording) == ("text", "YES")


def test_a_hold_lasts_at_most_sixty_minutes(conn: Connection) -> None:
    hold(conn, "A", 60, lifted=True)
    assert rejected(conn, INSERT.format("'B', now(), now() + interval '61 minutes'"))


@pytest.mark.parametrize(
    "values",
    [
        "'C', now(), now() + interval '1 minute'",  # unknown processor
        "'A', now(), now()",  # ends_at must be after starts_at
        "'A', now(), now() - interval '1 minute'",
    ],
)
def test_hold_checks(conn: Connection, values: str) -> None:
    assert rejected(conn, INSERT.format(values))


def test_only_one_hold_is_active_at_a_time(conn: Connection) -> None:
    first = hold(conn, "A")
    assert rejected(conn, INSERT.format("'B', now(), now() + interval '1 minute'"))
    conn.execute(text("UPDATE routing_holds SET lifted_at = now(), lifted_by = 'x' WHERE id = :i"), {"i": first})
    hold(conn, "B")
    hold(conn, "A", lifted=True)  # any number of ended holds


def test_deleting_the_action_keeps_the_hold(conn: Connection) -> None:
    incident, run, action = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO incidents (id, processor, source, status, title, opened_at)"
            " VALUES (:i, 'A', 'manual', 'detected', 't', now())"
        ),
        {"i": incident},
    )
    conn.execute(
        text("INSERT INTO agent_runs (id, incident_id, status) VALUES (:r, :i, 'running')"), {"r": run, "i": incident}
    )
    conn.execute(
        text(
            "INSERT INTO agent_actions (id, run_id, kind, status, rationale, confidence, expires_at)"
            " VALUES (:a, :r, 'hold_processor', 'executed', 'x', 'high', now())"
        ),
        {"a": action, "r": run},
    )
    conn.execute(
        text(
            "INSERT INTO routing_holds (id, processor, starts_at, ends_at, action_id)"
            " VALUES (gen_random_uuid(), 'A', now(), now() + interval '1 minute', :a)"
        ),
        {"a": action},
    )
    conn.execute(text("DELETE FROM agent_actions WHERE id = :a"), {"a": action})
    assert conn.execute(text("SELECT action_id FROM routing_holds")).scalar_one() is None


def test_migration_0010_adds_held_and_downgrades_even_with_held_events(engine: Engine) -> None:
    config = alembic_config()
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE payments, payment_events RESTART IDENTITY CASCADE"))
        connection.execute(
            text(
                "INSERT INTO payments (id, amount_minor, currency, status, attempt_no, processor, correlation_id)"
                " VALUES (:p, 100, 'USD', 'routed', 1, 'B', 'c')"
            ),
            {"p": PAYMENT_ID},
        )
        connection.execute(
            text(
                "INSERT INTO payment_events (payment_id, seq, attempt_no, type, processor, reason, correlation_id)"
                " VALUES (:p, 1, 1, 'payment.routed', 'B', 'held', 'c')"
            ),
            {"p": PAYMENT_ID},
        )
        assert "'held'" in str(connection.execute(text(REASON_CHECK)).scalar_one())
    try:
        command.downgrade(config, "0009")
        assert "routing_holds" not in inspect(engine).get_table_names()
        with engine.connect() as connection:
            assert "'held'" not in str(connection.execute(text(REASON_CHECK)).scalar_one())
            assert connection.execute(text("SELECT reason FROM payment_events")).scalar_one() == "initial"
        assert "model_wording" not in {c["name"] for c in inspect(engine).get_columns("agent_actions")}
    finally:
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE payments, payment_events RESTART IDENTITY CASCADE"))
    assert "routing_holds" in inspect(engine).get_table_names()
