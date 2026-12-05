"""The agent run store (REL-69, docs/architecture/ops-agent.md "Run record" and "Failure handling").

Used by the investigation loop in REL-70; tested here. Every function works inside the caller's transaction.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.models import AgentRun, AgentStep, Incident


class StaleAttemptError(Exception):
    """A step write named an attempt the run has moved past: the result of an abandoned attempt is never stored."""


class RunNotFoundError(Exception):
    """The run row is gone (the demo reset or retention removed it): the attempt ends quietly."""


def create_run_if_absent(session: Session, incident_id: uuid.UUID) -> uuid.UUID | None:
    """Start the incident's run in `running` (no lease yet, so it is claimable); None when it already has one."""
    statement = (
        insert(AgentRun)
        .values(id=uuid.uuid4(), incident_id=incident_id, status="running")
        .on_conflict_do_nothing(index_elements=[AgentRun.incident_id])
        .returning(AgentRun.id)
    )
    return session.execute(statement).scalar_one_or_none()


def append_step(
    session: Session,
    run_id: uuid.UUID,
    attempt: int,
    kind: str,
    *,
    rationale: str,
    source: str = "rules",
    model: str | None = None,
    inputs: dict[str, Any] | None = None,
    output: dict[str, Any] | None = None,
    fallback_reason: str | None = None,
    confidence: str | None = None,
    duration_ms: int = 0,
) -> int:
    """Append a step and return its `seq` (max + 1), allocated under a lock on the run row.

    Raises RunNotFoundError when the run is gone and StaleAttemptError when `attempt` is not the run's current one.
    """
    current = session.execute(
        sa.select(AgentRun.attempt).where(AgentRun.id == run_id).with_for_update()
    ).scalar_one_or_none()
    if current is None:
        raise RunNotFoundError(str(run_id))
    if current != attempt:
        raise StaleAttemptError(f"run {run_id} is on attempt {current}, not {attempt}")
    seq = (session.execute(sa.select(sa.func.max(AgentStep.seq)).where(AgentStep.run_id == run_id)).scalar() or 0) + 1
    session.execute(
        sa.insert(AgentStep).values(
            run_id=run_id,
            seq=seq,
            attempt=attempt,
            kind=kind,
            inputs=inputs or {},
            output=output or {},
            rationale=rationale,
            source=source,
            model=model,
            fallback_reason=fallback_reason,
            confidence=confidence,
            duration_ms=duration_ms,
        )
    )
    return seq


def purge_old_runs(session: Session, now: datetime, retention_days: int) -> int:
    """Delete finished runs of resolved incidents that finished before `now - retention_days`; return the count.

    Running and waiting runs have no `finished_at`, and a run of an unresolved incident is kept whatever its age.
    Steps and actions go by the cascade.
    """
    cutoff = now - timedelta(days=retention_days)
    resolved = sa.select(Incident.id).where(Incident.status == "resolved")
    result = session.execute(
        sa.delete(AgentRun).where(
            AgentRun.finished_at.is_not(None), AgentRun.finished_at < cutoff, AgentRun.incident_id.in_(resolved)
        )
    )
    return int(getattr(result, "rowcount", 0))


def configured_retention_days() -> int:
    """`AGENT_RUN_RETENTION_DAYS` (default 30)."""
    return get_settings().agent_run_retention_days
