"""Build agent fixtures on real incident rows made by the detector's own `open_incident`."""

import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from app.agent.facts import RunFacts
from app.explain.model import ModelUnavailable
from app.incidents.detector import open_incident
from app.incidents.linking import link_failures
from app.incidents.summary import LinkedEvent
from tests.incidents.helpers import routed, seed_failure

Factory = sessionmaker[Session]
NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def make_incident(factory: Factory, processor: str | None = None, status: str = "detected") -> uuid.UUID:
    """A manual incident; `status` moves it on (a resolved one is no longer open)."""
    with factory.begin() as session:
        incident_id = open_incident(session, processor, "manual", "test incident", datetime.now(UTC), None)
        assert incident_id is not None
        if status != "detected":
            session.execute(
                sa.text(
                    "UPDATE incidents SET status = :s, resolved_at = CASE WHEN :s = 'resolved' THEN now() END"
                    " WHERE id = :i"
                ),
                {"s": status, "i": incident_id},
            )
    return incident_id


def make_run(
    factory: Factory,
    incident_id: uuid.UUID,
    status: str = "running",
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> uuid.UUID:
    run_id = uuid.uuid4()
    final = status in ("completed", "failed")
    with factory.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO agent_runs (id, incident_id, status, started_at, finished_at)"
                " VALUES (:id, :inc, :st, :started, :finished)"
            ),
            {
                "id": run_id,
                "inc": incident_id,
                "st": status,
                "started": started_at or NOW,
                "finished": (finished_at or (started_at or NOW) + timedelta(minutes=5)) if final else None,
            },
        )
    return run_id


def make_action(
    factory: Factory,
    run_id: uuid.UUID,
    status: str = "pending",
    kind: str = "triage_incident",
    params: dict[str, Any] | None = None,
) -> uuid.UUID:
    action_id = uuid.uuid4()
    with factory.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO agent_actions (id, run_id, kind, params, status, rationale, confidence, expires_at)"
                " VALUES (:id, :run, :kind, CAST(:params AS jsonb), :st, 'because', 'high',"
                " now() + interval '30 minutes')"
            ),
            {"id": action_id, "run": run_id, "kind": kind, "st": status, "params": json.dumps(params or {})},
        )
    return action_id


def make_hold(
    factory: Factory,
    processor: str = "A",
    *,
    minutes: int = 10,
    started_minutes_ago: int = 0,
    lifted: bool = False,
    action_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """A hold row: it starts `started_minutes_ago` minutes ago and lasts `minutes` (so it may already have ended)."""
    hold_id = uuid.uuid4()
    with factory.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO routing_holds (id, processor, starts_at, ends_at, lifted_at, lifted_by, action_id)"
                " VALUES (:id, :p, now() - make_interval(mins => :ago),"
                " now() - make_interval(mins => :ago) + make_interval(mins => :mins),"
                " CASE WHEN :lifted THEN now() END, CASE WHEN :lifted THEN 'console' END, :action)"
            ),
            {
                "id": hold_id,
                "p": processor,
                "ago": started_minutes_ago,
                "mins": minutes,
                "lifted": lifted,
                "action": action_id,
            },
        )
    return hold_id


def pending_for(
    factory: Factory, incident_id: uuid.UUID, kind: str, params: dict[str, Any] | None = None
) -> tuple[uuid.UUID, uuid.UUID]:
    """A waiting run with one pending action of `kind` on the incident: (run id, action id)."""
    run_id = make_run(factory, incident_id, "waiting")
    return run_id, make_action(factory, run_id, "pending", kind, params)


def row(factory: Factory, sql: str, **params: Any) -> Any:
    with factory() as session:
        return session.execute(sa.text(sql), params).scalar_one()


# --- REL-70 builders ---------------------------------------------------------------------------------------------


def linked_events(count: int, reason: str = "outage", processor: str = "A") -> list[LinkedEvent]:
    return [
        LinkedEvent(i + 1, f"p{i}", "attempt.authorize_result", reason, processor, NOW + timedelta(seconds=i))
        for i in range(count)
    ]


def facts(**changes: Any) -> RunFacts:
    """Plain facts for the pure rules; `linked` sets both the linked count and that many outage events."""
    linked = changes.pop("linked", 12)
    base: dict[str, Any] = {
        "incident_id": uuid.uuid4(),
        "processor": "A",
        "source": "rule",
        "status": "detected",
        "title": "Processor A avoided",
        "opened_at": NOW,
        "recovered_at": None,
        "triaged_at": None,
        "resolved_at": None,
        "run_started_at": NOW + timedelta(seconds=5),
        "window_start": NOW - timedelta(seconds=60),
        "window_end": NOW + timedelta(minutes=1),
        "linked_count": linked,
        "failure_counts": {"outage": linked} if linked else {},
        "events": linked_events(linked),
    }
    base.update(changes)
    return RunFacts(**base)


class FakeModel:
    """A model client that answers from a dict (or raises); it records every prompt it receives."""

    name = "fake-model"

    def __init__(
        self,
        answer: dict[str, Any] | str | None = None,
        raises: str | None = None,
        on_call: Callable[[], None] | None = None,
    ) -> None:
        self.answer = answer
        self.raises = raises
        self.on_call = on_call
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.on_call:
            self.on_call()
        if self.raises:
            raise ModelUnavailable(self.raises)
        return self.answer if isinstance(self.answer, str) else json.dumps(self.answer)


def outage_incident(
    factory: Factory,
    failures: int = 12,
    reasons: list[str] | None = None,
    a: str = "avoided",
    b: str = "preferred",
    status: str = "detected",
    recovered: bool = False,
) -> uuid.UUID:
    """A rule-style incident on Processor A built from real events: failing payments, routed health, the links."""
    for i in range(failures):
        reason = reasons[i % len(reasons)] if reasons else "outage"
        seed_failure(factory, "A", reason, kind="attempt.authorize_result")
    routed(factory, a, b)
    opened = datetime.now(UTC)
    with factory.begin() as session:
        incident_id = open_incident(session, "A", "rule", "Processor A avoided", opened, None)
        assert incident_id is not None
        link_failures(session, incident_id, "A", opened - timedelta(hours=1), opened + timedelta(minutes=1))
        if status != "detected":
            session.execute(
                sa.text(
                    "UPDATE incidents SET status = :s, triaged_at = now(),"
                    " resolved_at = CASE WHEN :s = 'resolved' THEN now() END WHERE id = :i"
                ),
                {"s": status, "i": incident_id},
            )
        if recovered:
            session.execute(sa.text("UPDATE incidents SET recovered_at = now() WHERE id = :i"), {"i": incident_id})
    return incident_id


def run_steps(factory: Factory, run_id: uuid.UUID) -> list[dict[str, Any]]:
    with factory() as session:
        rows = session.execute(sa.text("SELECT * FROM agent_steps WHERE run_id = :r ORDER BY seq"), {"r": run_id})
        return [dict(r) for r in rows.mappings()]


def the_run(factory: Factory, incident_id: uuid.UUID) -> dict[str, Any]:
    with factory() as session:
        result = session.execute(sa.text("SELECT * FROM agent_runs WHERE incident_id = :i"), {"i": incident_id})
        return dict(result.mappings().one())


def actions(factory: Factory, run_id: uuid.UUID) -> list[dict[str, Any]]:
    with factory() as session:
        rows = session.execute(
            sa.text("SELECT * FROM agent_actions WHERE run_id = :r ORDER BY proposed_at, id"), {"r": run_id}
        )
        return [dict(r) for r in rows.mappings()]


def finalize_payments(session: Session) -> None:
    """Every payment captured on Processor A (final), so none can be re-driven."""
    session.execute(
        sa.text(
            "UPDATE payments SET status = 'captured', attempt_no = 1, processor = 'A', is_final = true,"
            " final_at = now()"
        )
    )
