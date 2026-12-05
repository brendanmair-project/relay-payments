"""Evidence for one agent run (REL-70, ops-agent.md "What the agent does", steps 1 and 2).

`gather_facts` reads one incident and what the run needs to judge it, in the caller's session: the linked payments
with their failure reasons and counts (`incident_payments`, the events `load_facts` links), the `health` the router
recorded on each `payment.routed` event in the incident window, which linked payments the sweeper's re-drive would
touch, and whether recovery is recorded. It selects columns, never a payment row: a payment `description` is never
read, so it cannot reach a step or the model (ADR-0012).
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.api.schemas import iso_utc
from app.db.models import AgentAction, AgentRun, Incident, IncidentPayment, Payment, PaymentEvent, RoutingHold
from app.incidents.linking import failure_on, lookback
from app.incidents.summary import LinkedEvent
from app.routing.holds import active_hold
from app.worker.sweeper import redrivable as redrivable_condition

RECENT_MINUTES = 15  # the "recent analytics" the gather step reports: payments created lately, by status


@dataclass(frozen=True)
class RunFacts:
    incident_id: uuid.UUID
    processor: str | None
    source: str
    status: str
    title: str
    opened_at: datetime
    recovered_at: datetime | None
    triaged_at: datetime | None
    resolved_at: datetime | None
    run_started_at: datetime
    window_start: datetime
    window_end: datetime
    linked_count: int = 0
    failure_counts: dict[str, int] = field(default_factory=dict)  # reason -> linked payments with that failure
    events: list[LinkedEvent] = field(default_factory=list)
    health: dict[str, dict[str, int]] = field(default_factory=dict)  # processor -> state -> routed events in window
    both_avoided: bool = False  # some `payment.routed` in the window saw both processors `avoided`
    other_state: str | None = None  # the other processor's state on the latest routed event in the window
    redrivable: int = 0
    recovery_recorded: bool = False
    recent_payments: dict[str, int] = field(default_factory=dict)
    routed_other: int = 0  # `payment.routed` events to the other processor in the window (failover evidence)
    hold_active: bool = False  # a routing hold is active now (ADR-0019 decision 3)
    rejected: dict[str, datetime] = field(default_factory=dict)  # kind -> when a person last rejected it (REL-72)
    lifted: dict[str, datetime] = field(default_factory=dict)  # kind -> when a person lifted this run's hold
    as_of: datetime | None = None  # the clock the facts were gathered at; the rejection window counts from it


def _other(processor: str | None) -> str | None:
    return {"A": "B", "B": "A"}.get(processor or "")


def gather_facts(session: Session, run_id: uuid.UUID, now: datetime) -> RunFacts:
    """Read the facts for `run_id`'s incident; raises LookupError when the run or its incident is gone."""
    run = session.execute(
        sa.select(AgentRun.incident_id, AgentRun.started_at).where(AgentRun.id == run_id)
    ).one_or_none()
    if run is None:
        raise LookupError(str(run_id))
    incident = session.get(Incident, run.incident_id)
    if incident is None:
        raise LookupError(str(run.incident_id))
    window_start = incident.opened_at - lookback()
    window_end = incident.recovered_at or incident.resolved_at or now
    linked = IncidentPayment.incident_id == incident.id

    linked_count = session.execute(sa.select(sa.func.count()).where(linked)).scalar_one()
    redrivable = session.execute(
        sa.select(sa.func.count())
        .select_from(Payment)
        .join(IncidentPayment, IncidentPayment.payment_id == Payment.id)
        .where(linked, redrivable_condition())
    ).scalar_one()

    events: list[LinkedEvent] = []
    if incident.processor is not None:
        query = (
            sa.select(
                PaymentEvent.id,
                PaymentEvent.payment_id,
                PaymentEvent.type,
                PaymentEvent.reason,
                PaymentEvent.processor,
                PaymentEvent.occurred_at,
            )
            .join(IncidentPayment, IncidentPayment.payment_id == PaymentEvent.payment_id)
            .where(linked, failure_on(incident.processor), PaymentEvent.occurred_at >= window_start)
            .order_by(PaymentEvent.occurred_at, PaymentEvent.id)
        )
        if incident.recovered_at or incident.resolved_at:
            query = query.where(PaymentEvent.occurred_at <= window_end)
        events = [
            LinkedEvent(e.id, str(e.payment_id), e.type, e.reason, e.processor, e.occurred_at)
            for e in session.execute(query)
        ]
    reasons: dict[str, set[str]] = {}
    for e in events:
        if e.reason:
            reasons.setdefault(e.reason, set()).add(e.payment_id)

    health, both_avoided, other_state = _health(session, incident.processor, window_start, window_end)
    other = _other(incident.processor)
    routed_other = 0
    if other is not None:
        routed_other = session.execute(
            sa.select(sa.func.count()).where(
                PaymentEvent.type == "payment.routed",
                PaymentEvent.processor == other,
                PaymentEvent.occurred_at >= window_start,
                PaymentEvent.occurred_at <= window_end,
            )
        ).scalar_one()
    recent = session.execute(
        sa.select(Payment.status, sa.func.count())
        .where(Payment.created_at >= now - timedelta(minutes=RECENT_MINUTES))
        .group_by(Payment.status)
    ).all()
    return RunFacts(
        incident_id=incident.id,
        processor=incident.processor,
        source=incident.source,
        status=incident.status,
        title=incident.title,
        opened_at=incident.opened_at,
        recovered_at=incident.recovered_at,
        triaged_at=incident.triaged_at,
        resolved_at=incident.resolved_at,
        run_started_at=run.started_at,
        window_start=window_start,
        window_end=window_end,
        linked_count=int(linked_count),
        failure_counts={reason: len(ids) for reason, ids in sorted(reasons.items())},
        events=events,
        health=health,
        both_avoided=both_avoided,
        other_state=other_state,
        redrivable=int(redrivable),
        recovery_recorded=incident.recovered_at is not None,
        recent_payments={str(status): int(count) for status, count in recent},
        routed_other=int(routed_other),
        hold_active=active_hold(session) is not None,
        rejected=_rejections(session, run_id),
        lifted=_lifts(session, run_id),
        as_of=now,
    )


def _rejections(session: Session, run_id: uuid.UUID) -> dict[str, datetime]:
    """The latest rejection time of each action kind in this run (a pending, executed or expired action is not one)."""
    rows = session.execute(
        sa.select(AgentAction.kind, sa.func.max(AgentAction.decided_at))
        .where(AgentAction.run_id == run_id, AgentAction.status == "rejected", AgentAction.decided_at.is_not(None))
        .group_by(AgentAction.kind)
    )
    return {str(kind): decided for kind, decided in rows if decided is not None}


AUTOMATIC_LIFTS = ("expired", "incident_resolved")  # a hold that ended by time, or with the incident, no person ended


def _lifts(session: Session, run_id: uuid.UUID) -> dict[str, datetime]:
    """When a person last lifted a hold that an action of this run created, as `hold_processor` (REL-77).

    A lift counts like a rejection: the person ended the hold on purpose, so it is not proposed again at once.
    """
    lifted = session.execute(
        sa.select(sa.func.max(RoutingHold.lifted_at))
        .join(AgentAction, AgentAction.id == RoutingHold.action_id)
        .where(
            AgentAction.run_id == run_id,
            RoutingHold.lifted_at.is_not(None),
            RoutingHold.lifted_by.not_in(AUTOMATIC_LIFTS),
        )
    ).scalar_one()
    return {"hold_processor": lifted} if lifted is not None else {}


def _health(
    session: Session, processor: str | None, start: datetime, end: datetime
) -> tuple[dict[str, dict[str, int]], bool, str | None]:
    """What routing saw: states per processor over the window, whether both were avoided at once, the other's latest."""
    params = {"start": start, "end": end}
    counts: dict[str, Counter[str]] = {}
    rows = session.execute(
        sa.text(
            "SELECT h.key, h.value->>'state', count(*) FROM payment_events e, jsonb_each(e.data->'health') h"
            " WHERE e.type = 'payment.routed' AND e.occurred_at >= :start AND e.occurred_at <= :end GROUP BY 1, 2"
        ),
        params,
    )
    for processor_name, state, count in rows:
        counts.setdefault(processor_name, Counter())[state] = int(count)
    both: bool = session.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM payment_events e"
            " WHERE e.type = 'payment.routed' AND e.occurred_at >= :start AND e.occurred_at <= :end"
            " AND e.data->'health'->'A'->>'state' = 'avoided' AND e.data->'health'->'B'->>'state' = 'avoided')"
        ),
        params,
    ).scalar_one()
    other = _other(processor)
    other_state = None
    if other is not None:
        other_state = session.execute(
            sa.text(
                "SELECT e.data->'health'->CAST(:other AS text)->>'state' FROM payment_events e"
                " WHERE e.type = 'payment.routed' AND e.occurred_at >= :start AND e.occurred_at <= :end"
                " AND e.data->'health'->CAST(:other AS text)->>'state' IS NOT NULL"  # adaptive events carry no health
                " ORDER BY e.id DESC LIMIT 1"
            ),
            {**params, "other": other},
        ).scalar_one_or_none()
    return {p: dict(c) for p, c in sorted(counts.items())}, bool(both), other_state


def facts_inputs(facts: RunFacts) -> dict[str, Any]:
    """The facts as the JSON a step stores in `inputs` (never a payment description, id or amount)."""
    return {
        "incident_id": str(facts.incident_id),
        "processor": facts.processor,
        "source": facts.source,
        "status": facts.status,
        "opened_at": iso_utc(facts.opened_at),
        "recovered_at": iso_utc(facts.recovered_at) if facts.recovered_at else None,
        "window": {"start": iso_utc(facts.window_start), "end": iso_utc(facts.window_end)},
        "linked_payments": facts.linked_count,
        "failure_reasons": dict(facts.failure_counts),
        "health_samples": {p: dict(states) for p, states in facts.health.items()},
        "both_processors_avoided": facts.both_avoided,
        "other_processor_state": facts.other_state,
        "redrivable_payments": facts.redrivable,
        "recovery_recorded": facts.recovery_recorded,
        "recent_payments_by_status": dict(facts.recent_payments),
        "routed_to_other_processor": facts.routed_other,
        "hold_active": facts.hold_active,
    }
