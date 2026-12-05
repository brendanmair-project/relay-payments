"""Approval and execution of allowlisted actions (REL-71, ops-agent.md "Executing actions", ADR-0019 decision 3).

`approve` runs in two transactions so that a failure is still recorded:

1. Lock the run row, then the action row (the order every writer here uses, so none deadlocks). Not `pending` is 409
   `action_not_pending` and changes nothing: that is the idempotency of a retried approval, and two concurrent approvals
   serialise on the lock, so exactly one runs. A kind outside the allowlist is refused (`rejected`, 409
   `action_not_allowed`); past `expires_at`, or allowlist conditions that no longer hold, sets `expired` with the
   reason, commits and answers 409 `action_expired`. Otherwise the effect is applied and the action set to `executed`
   with its result in the same transaction.
2. If the effect raises, that transaction rolls back (so none of its changes stay), and a new transaction sets `failed`
   with the error and answers 409 `action_failed`. A failed action is never retried; the agent proposes afresh.

Every outcome writes a `decision` step, an executed or failed action also an `action_result` step, and a `waiting` run
returns to `running` (lease cleared) so the agent evaluates the rules again. A run an attempt is working on keeps its
lease: that attempt re-reads the facts itself. The effects are in `EFFECTS`; none is chosen from model text.
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from app.agent.facts import RunFacts, gather_facts
from app.agent.store import append_step
from app.api.schemas import iso_utc
from app.db.models import AgentAction, AgentRun, IncidentPayment, Payment, RoutingHold
from app.errors import ApiError
from app.incidents.state import RESOLVED, TRIAGED
from app.incidents.transitions import InvalidTransitionError, transition_incident
from app.routing.holds import DEFAULT_MINUTES, MAX_MINUTES, active_hold, new_hold, other_of
from app.worker.sweeper import redrivable, redrive_payment

log = logging.getLogger("relay.agent")

CONSOLE = "console"
SYSTEM = "system"
EXPIRED = "expired"
PREFERRED = "preferred"


class NoLongerAllowedError(Exception):
    """Raised by an effect when its allowlist condition stopped holding before it changed anything."""


@dataclass(frozen=True)
class Context:
    run_id: uuid.UUID
    action_id: uuid.UUID
    incident_id: uuid.UUID
    params: dict[str, Any]
    now: datetime


# --- allowlist conditions (ADR-0019 decision 3) ----------------------------------------------------------------------


def not_allowed_reason(kind: str, params: dict[str, Any], facts: RunFacts) -> str | None:
    """Why `kind` is no longer allowed on these facts, or None when it still is."""
    if facts.status == RESOLVED:
        return "the incident is resolved"
    if kind == "triage_incident":
        return None if facts.status == "detected" else f"the incident is {facts.status}, not detected"
    if kind == "hold_processor":
        if facts.processor is None:
            return "the incident names no processor"
        if params.get("processor") != facts.processor:
            return f"the hold names Processor {params.get('processor')}, not Processor {facts.processor}"
        if facts.recovery_recorded:
            return "recovery is recorded"
        if facts.other_state != PREFERRED:
            return f"the other processor is not preferred (it is {facts.other_state or 'unknown'})"
        if facts.hold_active:
            return "a hold is already active"
        return None
    if kind == "redrive_payments":
        return None if facts.redrivable > 0 else "no linked payment can be re-driven"
    if kind == "resolve_incident":
        if facts.status != TRIAGED:
            return f"the incident is {facts.status}, not triaged"
        return None if facts.recovery_recorded else "recovery is not recorded"
    return "the kind is not on the allowlist"


# --- effects ---------------------------------------------------------------------------------------------------------


def _triage(session: Session, ctx: Context) -> dict[str, Any]:
    return _transition(session, ctx, TRIAGED)


def _resolve(session: Session, ctx: Context) -> dict[str, Any]:
    return _transition(session, ctx, RESOLVED)


def _transition(session: Session, ctx: Context, target: str) -> dict[str, Any]:
    try:
        incident = transition_incident(session, ctx.incident_id, target, ctx.now)
    except InvalidTransitionError as invalid:
        raise NoLongerAllowedError(str(invalid)) from None
    stamp = incident.triaged_at if target == TRIAGED else incident.resolved_at
    result: dict[str, Any] = {
        "incident_id": str(incident.id),
        "status": incident.status,
        "at": iso_utc(stamp) if stamp else None,
    }
    if target == RESOLVED:  # a hold must not outlive its incident
        result["lifted_holds"] = [h["hold_id"] for h in lift_run_holds(session, ctx.run_id)]
    return result


def _redrive(session: Session, ctx: Context) -> dict[str, Any]:
    now = session.execute(sa.select(sa.func.now())).scalar_one()  # the clock that stamps `status_changed_at`
    ids = session.scalars(
        sa.select(Payment.id)
        .join(IncidentPayment, IncidentPayment.payment_id == Payment.id)
        .where(IncidentPayment.incident_id == ctx.incident_id, redrivable())
        .order_by(Payment.created_at, Payment.id)
    ).all()
    done = [str(pid) for pid in ids if redrive_payment(session, pid, now, redrivable()) is not None]
    if not done:
        raise NoLongerAllowedError("no linked payment can be re-driven")
    return {"redriven": len(done), "payments": done}


def _hold(session: Session, ctx: Context) -> dict[str, Any]:
    processor = ctx.params.get("processor")
    if processor not in ("A", "B"):
        raise ValueError(f"a hold names Processor A or B, not {processor!r}")
    minutes = ctx.params.get("minutes", DEFAULT_MINUTES)
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 1 <= minutes <= MAX_MINUTES:
        raise ValueError(f"a hold lasts 1 to {MAX_MINUTES} minutes, not {minutes!r}")
    if active_hold(session) is not None:
        raise NoLongerAllowedError("a hold is already active")
    hold_id = new_hold(session, processor, minutes, ctx.action_id)
    hold = session.get(RoutingHold, hold_id)
    assert hold is not None
    return {
        "hold_id": str(hold_id),
        "processor": processor,
        "minutes": minutes,
        "starts_at": iso_utc(hold.starts_at),
        "ends_at": iso_utc(hold.ends_at),
    }


Effect = Callable[[Session, Context], dict[str, Any]]
EFFECTS: dict[str, Effect] = {
    "triage_incident": _triage,
    "hold_processor": _hold,
    "redrive_payments": _redrive,
    "resolve_incident": _resolve,
}
ALLOWLIST: tuple[str, ...] = tuple(EFFECTS)


def result_sentence(kind: str, result: dict[str, Any]) -> str:
    if kind == "triage_incident":
        return "The incident is now triaged."
    if kind == "resolve_incident":
        lifted = result.get("lifted_holds") or []
        return "The incident is now resolved." + (
            f" {len(lifted)} active routing {'hold was' if len(lifted) == 1 else 'holds were'} lifted with it."
            if lifted
            else ""
        )
    if kind == "redrive_payments":
        n = result["redriven"]
        return f"{n} linked {'payment was' if n == 1 else 'payments were'} re-driven."
    p = result["processor"]
    return (
        f"Processor {p} is held for {result['minutes']} minutes, until {result['ends_at']}; new payments go to "
        f"Processor {other_of(p)} while it is preferred."
    )


# --- shared steps ----------------------------------------------------------------------------------------------------


def lock_run_and_action(session: Session, run_id: uuid.UUID, action_id: uuid.UUID) -> tuple[Any, AgentAction]:
    """Lock the run row, then the action row; 404 when either is missing or the action is another run's."""
    run = session.execute(
        sa.select(AgentRun.attempt, AgentRun.incident_id).where(AgentRun.id == run_id).with_for_update()
    ).one_or_none()
    action = session.scalar(
        sa.select(AgentAction).where(AgentAction.id == action_id, AgentAction.run_id == run_id).with_for_update()
    )
    if run is None or action is None:
        raise ApiError(404, "not_found", "agent action not found")
    return run, action


def _back_to_running(session: Session, run_id: uuid.UUID) -> None:
    session.execute(
        sa.update(AgentRun)
        .where(AgentRun.id == run_id, AgentRun.status == "waiting")
        .values(status="running", lease_expires_at=None)
    )


def expire_action(
    session: Session,
    run_id: uuid.UUID,
    action: AgentAction,
    attempt: int,
    now: datetime,
    reason: str,
    by: str = "approval",
) -> None:
    """Set a pending action `expired` with `reason` (`expired`, or `no longer allowed: ...`); add a `decision` step."""
    session.execute(
        sa.update(AgentAction)
        .where(AgentAction.id == action.id)
        .values(status=EXPIRED, decided_at=now, decision_reason=reason)
    )
    rationale = (
        "The recommendation expired without a decision."
        if reason == EXPIRED
        else f"The recommendation expired because it is {reason}."
    )
    append_step(
        session,
        run_id,
        attempt,
        "decision",
        rationale=rationale,
        inputs={"by": by},
        output={"action_id": str(action.id), "kind": action.kind, "status": EXPIRED, "reason": reason},
    )
    _back_to_running(session, run_id)


def _decision_step(
    session: Session, run_id: uuid.UUID, attempt: int, action: AgentAction, status: str, rationale: str, **extra: Any
) -> None:
    append_step(
        session,
        run_id,
        attempt,
        "decision",
        rationale=rationale,
        inputs={"by": "approval"},
        output={"action_id": str(action.id), "kind": action.kind, "status": status, **extra},
    )


def _refuse_not_pending(action: AgentAction) -> None:
    if action.status != "pending":
        raise ApiError(409, "action_not_pending", f"the action is {action.status}, not pending")


# --- approve and reject ----------------------------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(UTC)


class _EffectError(Exception):
    """Carries an effect's exception out of the first transaction so that it rolls back."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(str(cause))
        self.cause = cause


def approve(
    factory: sessionmaker[Session],
    run_id: uuid.UUID,
    action_id: uuid.UUID,
    decided_by: str = CONSOLE,
    clock: Callable[[], datetime] = _utc_now,
) -> None:
    """Approve and run a pending action once; raises ApiError 404, or 409 with `action_not_pending`, `action_expired`,
    `action_not_allowed` or `action_failed`."""
    now = clock()
    try:
        with factory.begin() as session:
            refusal = _approve_in_transaction(session, run_id, action_id, decided_by, now)
    except _EffectError as failure:
        _record_failure(factory, run_id, action_id, decided_by, now, failure.cause)
        log.warning("approved action failed", extra={"action_id": str(action_id), "error": str(failure)})
        raise ApiError(409, "action_failed", f"the action failed: {failure}") from None
    if refusal is not None:
        raise ApiError(409, *refusal)


def _approve_in_transaction(
    session: Session, run_id: uuid.UUID, action_id: uuid.UUID, decided_by: str, now: datetime
) -> tuple[str, str] | None:
    """Returns (code, message) for a refusal that must be committed first, None when the action executed."""
    run, action = lock_run_and_action(session, run_id, action_id)
    _refuse_not_pending(action)
    attempt = run.attempt
    kind = action.kind
    if kind not in ALLOWLIST or kind not in EFFECTS:
        reason = "kind not on the allowlist"
        session.execute(
            sa.update(AgentAction)
            .where(AgentAction.id == action_id)
            .values(status="rejected", decided_at=now, decided_by=SYSTEM, decision_reason=reason)
        )
        _decision_step(
            session,
            run_id,
            attempt,
            action,
            "rejected",
            f"The action {kind} is not on the allowlist, so it was refused.",
            decided_by=SYSTEM,
            reason=reason,
        )
        _back_to_running(session, run_id)
        return "action_not_allowed", f"{kind} is not on the allowlist"
    if now > action.expires_at:
        expire_action(session, run_id, action, attempt, now, EXPIRED)
        return "action_expired", "the recommendation expired before it was approved"
    facts = gather_facts(session, run_id, now)
    why = not_allowed_reason(kind, action.params, facts)
    if why is not None:
        reason = f"no longer allowed: {why}"
        expire_action(session, run_id, action, attempt, now, reason)
        return "action_expired", f"the recommendation is {reason}"
    ctx = Context(run_id, action_id, run.incident_id, dict(action.params), now)
    try:
        result = EFFECTS[kind](session, ctx)
    except NoLongerAllowedError as changed:
        reason = f"no longer allowed: {changed}"
        expire_action(session, run_id, action, attempt, now, reason)
        return "action_expired", f"the recommendation is {reason}"
    except Exception as error:
        raise _EffectError(error) from error
    session.execute(
        sa.update(AgentAction)
        .where(AgentAction.id == action_id)
        .values(status="executed", decided_at=now, decided_by=decided_by, executed_at=now, result=result)
    )
    _decision_step(
        session,
        run_id,
        attempt,
        action,
        "executed",
        f"{decided_by} approved {kind}.",
        decided_by=decided_by,
        decided_at=iso_utc(now),
    )
    append_step(
        session,
        run_id,
        attempt,
        "action_result",
        rationale=result_sentence(kind, result),
        inputs={"action_id": str(action_id), "kind": kind, "params": dict(action.params)},
        output=result,
    )
    _back_to_running(session, run_id)
    return None


def _record_failure(
    factory: sessionmaker[Session],
    run_id: uuid.UUID,
    action_id: uuid.UUID,
    decided_by: str,
    now: datetime,
    error: Exception,
) -> None:
    """The effect rolled back: store `failed` with the error and the two steps in a new transaction."""
    message = f"{type(error).__name__}: {error}"[:500]
    with factory.begin() as session:
        run, action = lock_run_and_action(session, run_id, action_id)
        if action.status != "pending":  # nothing else decides it while we hold no lock, but never overwrite a result
            return
        session.execute(
            sa.update(AgentAction)
            .where(AgentAction.id == action_id)
            .values(status="failed", decided_at=now, decided_by=decided_by, result={"error": message})
        )
        _decision_step(
            session,
            run_id,
            run.attempt,
            action,
            "failed",
            f"{decided_by} approved {action.kind}, but it failed.",
            decided_by=decided_by,
            decided_at=iso_utc(now),
        )
        append_step(
            session,
            run_id,
            run.attempt,
            "action_result",
            rationale=f"The action failed and its changes were rolled back: {message}",
            inputs={"action_id": str(action_id), "kind": action.kind, "params": dict(action.params)},
            output={"error": message},
        )
        _back_to_running(session, run_id)


def reject(
    factory: sessionmaker[Session],
    run_id: uuid.UUID,
    action_id: uuid.UUID,
    reason: str,
    decided_by: str = CONSOLE,
    clock: Callable[[], datetime] = _utc_now,
) -> None:
    """Reject a pending action with `reason`; nothing runs. 404 unknown, 409 `action_not_pending`."""
    now = clock()
    with factory.begin() as session:
        run, action = lock_run_and_action(session, run_id, action_id)
        _refuse_not_pending(action)
        session.execute(
            sa.update(AgentAction)
            .where(AgentAction.id == action_id)
            .values(status="rejected", decided_at=now, decided_by=decided_by, decision_reason=reason)
        )
        _decision_step(
            session,
            run_id,
            run.attempt,
            action,
            "rejected",
            f"{decided_by} rejected {action.kind}: {reason}",
            decided_by=decided_by,
            decided_at=iso_utc(now),
            reason=reason,
        )
        _back_to_running(session, run_id)


INCIDENT_RESOLVED = "incident_resolved"


def lift_run_holds(session: Session, run_id: uuid.UUID) -> list[dict[str, str]]:
    """Lift the active holds that an action of this run started (the incident is resolved): `lifted_by`
    `incident_resolved`. Returns `hold_id` and `processor` of each."""
    mine = sa.select(AgentAction.id).where(AgentAction.run_id == run_id)
    rows = session.execute(
        sa.update(RoutingHold)
        .where(RoutingHold.lifted_at.is_(None), RoutingHold.ends_at > sa.func.now(), RoutingHold.action_id.in_(mine))
        .values(lifted_at=sa.func.now(), lifted_by=INCIDENT_RESOLVED)
        .returning(RoutingHold.id, RoutingHold.processor)
    ).all()
    return [{"hold_id": str(r[0]), "processor": r[1]} for r in rows]


def note_hold_ended(session: Session, action_id: uuid.UUID | None, rationale: str, output: dict[str, Any]) -> None:
    """A `note` step on the run of the action that started a hold, when that run still exists and is not final."""
    if action_id is None:
        return
    run_id = session.scalar(sa.select(AgentAction.run_id).where(AgentAction.id == action_id))
    if run_id is None:
        return
    run = session.execute(
        sa.select(AgentRun.attempt, AgentRun.status).where(AgentRun.id == run_id).with_for_update()
    ).one_or_none()
    if run is None or run.status in ("completed", "failed"):
        return
    append_step(session, run_id, run.attempt, "note", rationale=rationale, inputs={"by": "hold"}, output=output)
