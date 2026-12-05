"""Routing holds (REL-71, ADR-0019 decision 3, ops-agent.md "Executing actions").

A hold is a row in PostgreSQL, read in the session the router already uses, so no process keeps state (PR-6) and every
worker sees the same hold. It is *active* while it is open (`lifted_at IS NULL`) and `ends_at > now()`; the database
clock is the one that stamps routing events. A held processor gets no new payment while the other is `preferred`; those
payments are routed with reason `held`. A hold never applies when the other processor is not `preferred`, so it can
never leave no usable processor. The static baseline never calls this module. Retries (`decide_retry`) are unchanged:
a retry always goes to the other processor of the failed attempt, hold or not.

The unique index allows one open hold. A hold that ended by time stays open until it is closed: `close_ended` (the agent
loop, and the hold action before it inserts a new hold) sets `lifted_at = ends_at` and `lifted_by = 'expired'`.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.db.models import RoutingHold
from app.domain.reasons import RoutedReason
from app.routing.health import PREFERRED, ProcessorHealth, health_snapshot
from app.routing.registry import RouteDecision

MAX_MINUTES = 60
DEFAULT_MINUTES = 10
EXPIRED = "expired"


def other_of(processor: str) -> str:
    return "B" if processor == "A" else "A"


def active_hold(session: Session) -> str | None:
    """The held processor, or None when no hold is active (open and not past `ends_at`)."""
    return session.scalar(
        sa.select(RoutingHold.processor).where(RoutingHold.lifted_at.is_(None), RoutingHold.ends_at > sa.func.now())
    )


def held_decision(session: Session, health: dict[str, ProcessorHealth]) -> RouteDecision | None:
    """Route to the other processor with reason `held` when a hold is active and the other is `preferred`."""
    held = active_hold(session)
    if held is None:
        return None
    other = other_of(held)
    if health[other].state != PREFERRED:
        return None
    data: dict[str, Any] = {**health_snapshot(health), "hold": {"processor": held}}
    return RouteDecision(other, RoutedReason.HELD.value, data)


def close_ended(session: Session, now: datetime | None = None) -> list[tuple[uuid.UUID, uuid.UUID | None, str]]:
    """Close open holds whose `ends_at` has passed; returns (id, action_id, processor) of each."""
    moment = sa.func.now() if now is None else now
    rows = session.execute(
        sa.update(RoutingHold)
        .where(RoutingHold.lifted_at.is_(None), RoutingHold.ends_at <= moment)
        .values(lifted_at=RoutingHold.ends_at, lifted_by=EXPIRED)
        .returning(RoutingHold.id, RoutingHold.action_id, RoutingHold.processor)
    ).all()
    return [(r[0], r[1], r[2]) for r in rows]


def new_hold(session: Session, processor: str, minutes: int, action_id: uuid.UUID | None) -> uuid.UUID:
    """Insert a hold starting now (database clock) for `minutes` (1 to 60); the caller has checked none is active."""
    if not 1 <= minutes <= MAX_MINUTES:
        raise ValueError(f"a hold lasts 1 to {MAX_MINUTES} minutes, not {minutes}")
    close_ended(session)
    hold_id = uuid.uuid4()
    session.execute(
        sa.insert(RoutingHold).values(
            id=hold_id,
            processor=processor,
            starts_at=sa.func.now(),
            ends_at=sa.func.now() + timedelta(minutes=minutes),
            action_id=action_id,
        )
    )
    return hold_id
