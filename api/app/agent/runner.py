"""The agent loop (REL-70, ops-agent.md "Run lifecycle", "Failure handling" and "Isolation").

One `tick` is one poll: start runs for unresolved incidents, expire pending actions past their expiry, complete runs
whose incident is resolved, set quiet `waiting` runs back to `running` after `AGENT_RECHECK_SECONDS`, then claim and
work every `running` run whose lease is empty or expired. Nothing depends on a message: a poll finds every unresolved
incident without a run, so none is missed and a repeated poll starts nothing twice (`create_run_if_absent`).

Every step write carries the claimed attempt (`append_step`), so a result from an abandoned attempt never changes the
current one. Each step is its own short transaction; the model is called with no transaction open and the lease is
renewed between steps. An expired lease bumps `attempt`; after three attempts the run is `failed` with a note.
"""

import logging
import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from app.agent.actions import EXPIRED, expire_action, lift_run_holds, not_allowed_reason, note_hold_ended
from app.agent.classify import ClassifyResult, classify, rules_rationale, rules_severity
from app.agent.factcheck import REASONING_CONTRADICTION, vet_wording
from app.agent.facts import RunFacts, facts_inputs, gather_facts
from app.agent.recommend import choose, write_recommendation
from app.agent.store import RunNotFoundError, StaleAttemptError, append_step, create_run_if_absent, purge_old_runs
from app.api.schemas import iso_utc
from app.db.models import AgentAction, AgentRun, AgentStep, Incident
from app.explain.model import ModelClient
from app.routing.holds import close_ended

log = logging.getLogger("relay.agent")

PURGE_EVERY = timedelta(hours=1)


@dataclass(frozen=True)
class AgentConfig:
    poll_seconds: float = 2
    recheck_seconds: float = 30
    lease_seconds: float = 60
    retention_days: int = 30
    model_timeout_seconds: float = 20
    max_attempts: int = 3

    @classmethod
    def from_env(cls) -> "AgentConfig":
        env = os.environ
        return cls(
            poll_seconds=float(env.get("AGENT_POLL_SECONDS", "2")),
            recheck_seconds=float(env.get("AGENT_RECHECK_SECONDS", "30")),
            lease_seconds=float(env.get("AGENT_LEASE_SECONDS", "60")),
            retention_days=int(env.get("AGENT_RUN_RETENTION_DAYS", "30")),
            model_timeout_seconds=float(env.get("AGENT_MODEL_TIMEOUT_SECONDS", "20")),
        )


@dataclass(frozen=True)
class Claim:
    run_id: uuid.UUID
    attempt: int
    work: bool  # False when the claim only closed the run as failed


def _ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _utc_now() -> datetime:
    return datetime.now(UTC)


class AgentRunner:
    def __init__(
        self,
        factory: sessionmaker[Session],
        model: ModelClient | None,
        config: AgentConfig | None = None,
        clock: Callable[[], datetime] = _utc_now,
        on_progress: Callable[[], None] = lambda: None,
    ) -> None:
        self.factory = factory
        self.model = model
        self.config = config or AgentConfig()
        self.clock = clock
        self.on_progress = on_progress
        self._last_purge: datetime | None = None

    # --- the poll -------------------------------------------------------------------------------------------------

    def tick(self) -> None:
        for stage in (
            self.start_runs,
            self.expire_actions,
            self.end_holds,
            self.complete_resolved,
            self.recheck_waiting,
        ):
            self._guard(stage.__name__, stage)
        self._guard("work_claimable", self.work_claimable)
        self._guard("purge", self._purge_if_due)

    def run(self, stop: threading.Event, heartbeat_path: Path | str) -> None:
        path = Path(heartbeat_path)
        self.on_progress = path.touch
        while not stop.is_set():
            self.tick()
            path.touch()
            stop.wait(self.config.poll_seconds)

    @staticmethod
    def _guard(name: str, stage: Callable[[], Any]) -> None:
        try:
            stage()
        except Exception:
            log.exception("agent stage failed", extra={"stage": name})

    def _purge_if_due(self) -> None:
        now = self.clock()
        if self._last_purge is not None and now - self._last_purge < PURGE_EVERY:
            return
        with self.factory.begin() as session:
            deleted = purge_old_runs(session, now, self.config.retention_days)
        self._last_purge = now
        if deleted:
            log.info("old agent runs deleted", extra={"runs": deleted})

    # --- sweeps ---------------------------------------------------------------------------------------------------

    def start_runs(self) -> int:
        """A run for every unresolved incident without one; duplicates and replays are absorbed by the constraint."""
        with self.factory.begin() as session:
            has_run = sa.exists().where(AgentRun.incident_id == Incident.id)
            ids = session.scalars(sa.select(Incident.id).where(Incident.status != "resolved", ~has_run)).all()
            return sum(1 for incident_id in ids if create_run_if_absent(session, incident_id) is not None)

    def expire_actions(self) -> int:
        """Pending actions past `expires_at`, or no longer allowed (ADR-0019 decision 3, the same conditions approval
        checks): `expired` with the reason, a `decision` step, and the run back to `running`."""
        now = self.clock()
        with self.factory() as session:
            pending = session.execute(
                sa.select(AgentAction.id, AgentAction.run_id).where(AgentAction.status == "pending")
            ).all()
        expired = 0
        for action_id, run_id in pending:
            try:
                expired += self._expire_one(run_id, action_id, now)
            except LookupError:  # the run or incident went away (demo reset, retention)
                continue
        return expired

    def _expire_one(self, run_id: uuid.UUID, action_id: uuid.UUID, now: datetime) -> int:
        with self.factory.begin() as session:
            attempt = session.execute(
                sa.select(AgentRun.attempt)
                .where(AgentRun.id == run_id)
                .with_for_update()  # run first, as approval does
            ).scalar_one_or_none()
            action = session.scalar(
                sa.select(AgentAction).where(AgentAction.id == action_id).with_for_update(skip_locked=True)
            )
            if attempt is None or action is None or action.status != "pending":
                return 0
            if action.expires_at < now:
                reason = EXPIRED
            else:
                why = not_allowed_reason(action.kind, action.params, gather_facts(session, run_id, now))
                if why is None:
                    return 0
                reason = f"no longer allowed: {why}"
            expire_action(session, run_id, action, attempt, now, reason, by="sweep")
            return 1

    def end_holds(self) -> int:
        """Close holds that ended by time (the unique index allows one open hold) and note it on the action's run."""
        with self.factory.begin() as session:
            closed = close_ended(session, self.clock())
            for hold_id, action_id, processor in closed:
                note_hold_ended(
                    session,
                    action_id,
                    f"The hold on Processor {processor} ended on time, so it gets new payments again.",
                    {"hold_id": str(hold_id), "processor": processor, "lifted_by": "expired"},
                )
        return len(closed)

    def complete_resolved(self) -> int:
        """Complete the runs of resolved incidents that no attempt is working on (a working one completes itself)."""
        now = self.clock()
        with self.factory.begin() as session:
            run_ids = session.scalars(
                sa.select(AgentRun.id)
                .join(Incident, Incident.id == AgentRun.incident_id)
                .where(
                    Incident.status == "resolved",
                    AgentRun.status.in_(("running", "waiting")),
                    sa.or_(
                        AgentRun.status == "waiting",
                        AgentRun.lease_expires_at.is_(None),
                        AgentRun.lease_expires_at < now,
                    ),
                )
                .with_for_update(of=AgentRun, skip_locked=True)
            ).all()
            return sum(1 for run_id in run_ids if self._complete(session, run_id, None, now))

    def recheck_waiting(self) -> int:
        """`waiting` runs with no pending action and no activity for `AGENT_RECHECK_SECONDS` go back to `running`."""
        cutoff = self.clock() - timedelta(seconds=self.config.recheck_seconds)
        last_step = (
            sa.select(sa.func.max(AgentStep.created_at)).where(AgentStep.run_id == AgentRun.id).scalar_subquery()
        )
        pending = sa.exists().where(AgentAction.run_id == AgentRun.id, AgentAction.status == "pending")
        with self.factory.begin() as session:
            result = session.execute(
                sa.update(AgentRun)
                .where(
                    AgentRun.status == "waiting", ~pending, sa.func.coalesce(last_step, AgentRun.started_at) < cutoff
                )
                .values(status="running", lease_expires_at=None)
            )
            return int(getattr(result, "rowcount", 0))

    def _complete(self, session: Session, run_id: uuid.UUID, attempt: int | None, now: datetime) -> bool:
        """Complete a run of a resolved incident: expire its pending action, write a note, close it."""
        current = session.execute(
            sa.select(AgentRun.attempt, AgentRun.status).where(AgentRun.id == run_id).with_for_update()
        ).one_or_none()
        if current is None or current.status not in ("running", "waiting") or (attempt and current.attempt != attempt):
            return False
        expired = session.execute(
            sa.update(AgentAction)
            .where(AgentAction.run_id == run_id, AgentAction.status == "pending")
            .values(status="expired", decided_at=now, decision_reason="incident resolved")
            .returning(AgentAction.id)
        ).all()
        lifted = lift_run_holds(session, run_id)
        append_step(
            session,
            run_id,
            current.attempt,
            "note",
            rationale="The incident is resolved, so the run is complete."
            + (" The pending recommendation expired." if expired else "")
            + "".join(f" The hold on Processor {h['processor']} was lifted." for h in lifted),
            inputs={"by": "sweep" if attempt is None else "attempt"},
            output={"expired_actions": [str(a.id) for a in expired], "lifted_holds": [h["hold_id"] for h in lifted]},
        )
        session.execute(
            sa.update(AgentRun)
            .where(AgentRun.id == run_id)
            .values(status="completed", finished_at=now, lease_expires_at=None)
        )
        return True

    # --- claiming and working -------------------------------------------------------------------------------------

    def _claim(self) -> Claim | None:
        now = self.clock()
        with self.factory.begin() as session:
            row = session.execute(
                sa.select(AgentRun.id, AgentRun.attempt, AgentRun.lease_expires_at)
                .where(
                    AgentRun.status == "running",
                    sa.or_(AgentRun.lease_expires_at.is_(None), AgentRun.lease_expires_at < now),
                )
                .order_by(AgentRun.started_at, AgentRun.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).one_or_none()
            if row is None:
                return None
            attempt = row.attempt
            if row.lease_expires_at is not None:  # a crashed or stalled attempt
                if attempt >= self.config.max_attempts:
                    append_step(
                        session,
                        row.id,
                        attempt,
                        "note",
                        rationale=f"The run was abandoned after {attempt} attempts without finishing, so it is failed.",
                        inputs={"by": "sweep"},
                        output={"attempts": attempt},
                    )
                    session.execute(
                        sa.update(AgentRun)
                        .where(AgentRun.id == row.id)
                        .values(status="failed", finished_at=now, lease_expires_at=None)
                    )
                    return Claim(row.id, attempt, False)
                attempt += 1
            lease = now + timedelta(seconds=self.config.lease_seconds)
            session.execute(
                sa.update(AgentRun).where(AgentRun.id == row.id).values(attempt=attempt, lease_expires_at=lease)
            )
            return Claim(row.id, attempt, True)

    def work_claimable(self) -> int:
        worked = 0
        while (claim := self._claim()) is not None:
            if not claim.work:
                continue
            worked += 1
            try:
                self._work(claim.run_id, claim.attempt)
            except (StaleAttemptError, RunNotFoundError, LookupError):
                log.info("attempt ended: the run moved on or is gone", extra={"run_id": str(claim.run_id)})
            except Exception:
                log.exception("attempt failed", extra={"run_id": str(claim.run_id), "attempt": claim.attempt})
        return worked

    def _renew(self, run_id: uuid.UUID, attempt: int) -> None:
        lease = self.clock() + timedelta(seconds=self.config.lease_seconds)
        with self.factory.begin() as session:
            result = session.execute(
                sa.update(AgentRun)
                .where(AgentRun.id == run_id, AgentRun.attempt == attempt, AgentRun.status == "running")
                .values(lease_expires_at=lease)
            )
        if not getattr(result, "rowcount", 0):
            raise StaleAttemptError(f"run {run_id} is no longer on attempt {attempt}")
        self.on_progress()

    def _step(self, run_id: uuid.UUID, attempt: int, kind: str, started: float, **fields: Any) -> None:
        with self.factory.begin() as session:
            append_step(session, run_id, attempt, kind, duration_ms=_ms(started), **fields)

    def _read(self, run_id: uuid.UUID) -> tuple[RunFacts, bool]:
        """The facts, and whether the last step was a `note` with no pending action (a quiet re-check candidate)."""
        started = self.clock()
        with self.factory() as session:  # closed before any model call
            facts = gather_facts(session, run_id, started)
            last = session.scalar(
                sa.select(AgentStep.kind).where(AgentStep.run_id == run_id).order_by(AgentStep.seq.desc()).limit(1)
            )
            pending = session.scalar(
                sa.select(sa.func.count()).where(AgentAction.run_id == run_id, AgentAction.status == "pending")
            )
        return facts, last == "note" and not pending

    def _work(self, run_id: uuid.UUID, attempt: int) -> None:
        reading = time.perf_counter()
        facts, was_quiet = self._read(run_id)
        read_ms = _ms(reading)
        if facts.status == "resolved":
            with self.factory.begin() as session:
                self._complete(session, run_id, attempt, self.clock())
            return
        if was_quiet and choose(facts, rules_severity(facts)).kind is None:
            self._finish(run_id, attempt)  # nothing changed since the last note: add no steps, call no model
            return

        started = time.perf_counter()
        self._step(
            run_id,
            attempt,
            "detect",
            started,
            rationale=(
                f"Incident {facts.status}, opened {iso_utc(facts.opened_at)} "
                f"by {'the detector' if facts.source == 'rule' else 'an analyst'}"
                f"{f' on Processor {facts.processor}' if facts.processor else ' with no processor'}."
            ),
            inputs={"incident_id": str(facts.incident_id), "attempt": attempt},
            output={
                "status": facts.status,
                "processor": facts.processor,
                "source": facts.source,
                "title": facts.title,
                "opened_at": iso_utc(facts.opened_at),
                "recovered_at": iso_utc(facts.recovered_at) if facts.recovered_at else None,
            },
        )
        self._renew(run_id, attempt)

        counts = ", ".join(f"{n} {reason}" for reason, n in sorted(facts.failure_counts.items())) or "no failures"
        self._step(
            run_id,
            attempt,
            "gather",
            time.perf_counter() - read_ms / 1000,  # the evidence read took `read_ms`
            rationale=(
                f"{facts.linked_count} linked payments ({counts}); {facts.redrivable} can be re-driven; "
                f"recovery {'is' if facts.recovery_recorded else 'is not'} recorded; "
                f"both processors avoided at once: {'yes' if facts.both_avoided else 'no'}."
            ),
            inputs={"incident_id": str(facts.incident_id), "window": facts_inputs(facts)["window"]},
            output=facts_inputs(facts),
        )
        self._renew(run_id, attempt)

        started = time.perf_counter()
        result = classify(facts, self.model)  # no transaction is open here: the model may be slow or down
        self._classified(run_id, attempt, facts, result, started)
        self._renew(run_id, attempt)

        started = time.perf_counter()
        with self.factory.begin() as session:
            write_recommendation(session, run_id, attempt, facts, result, self.clock(), _ms(started))
        self._renew(run_id, attempt)
        self._finish(run_id, attempt)

    def _classified(
        self, run_id: uuid.UUID, attempt: int, facts: RunFacts, result: ClassifyResult, started: float
    ) -> None:
        contradicted = vet_wording(facts, result).contradicted  # decision 8: never store prose that contradicts a fact
        if contradicted:
            result = replace(
                result,
                source="rules",
                model=None,
                fallback_reason=REASONING_CONTRADICTION,
                rationale=rules_rationale(facts, result.cause, result.severity),
            )
        with self.factory.begin() as session:
            append_step(
                session,
                run_id,
                attempt,
                "classify",
                rationale=result.rationale,
                source=result.source,
                model=result.model,
                inputs={
                    "linked_payments": facts.linked_count,
                    "failure_reasons": dict(facts.failure_counts),
                    "both_processors_avoided": facts.both_avoided,
                    "confidence": result.confidence_inputs,
                },
                output={
                    "cause": result.cause,
                    "severity": result.severity,
                    "source": result.source,
                    "model_answer": result.model_answer,
                    **({"contradicted": contradicted} if contradicted else {}),
                },
                fallback_reason=result.fallback_reason,
                confidence=result.confidence,
                duration_ms=_ms(started),
            )
            session.execute(
                sa.update(AgentRun)
                .where(AgentRun.id == run_id)
                .values(severity=result.severity, cause=result.cause, confidence=result.confidence)
            )

    def _finish(self, run_id: uuid.UUID, attempt: int) -> None:
        """`waiting` with the lease cleared, or `completed` when the incident was resolved meanwhile."""
        with self.factory.begin() as session:
            current = session.execute(
                sa.select(AgentRun.attempt, AgentRun.status, AgentRun.incident_id)
                .where(AgentRun.id == run_id)
                .with_for_update()
            ).one_or_none()
            if current is None or current.attempt != attempt or current.status != "running":
                return
            incident_status = session.scalar(sa.select(Incident.status).where(Incident.id == current.incident_id))
            if incident_status == "resolved":
                self._complete(session, run_id, attempt, self.clock())
                return
            session.execute(
                sa.update(AgentRun).where(AgentRun.id == run_id).values(status="waiting", lease_expires_at=None)
            )
