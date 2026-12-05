"""The incident transition, shared by the API and the agent's `triage_incident` and `resolve_incident` actions.

One function holds the lifecycle rule (state.py) and the row update, so a person at the API and an approved action
cannot disagree. It runs in the caller's transaction and locks the incident row.
"""

import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.db.models import Incident
from app.incidents.state import TRIAGED, can_transition


class TransitionNotFoundError(Exception):
    """No incident has this id."""


class InvalidTransitionError(Exception):
    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"cannot move from {current} to {target}")
        self.current, self.target = current, target


def transition_incident(session: Session, incident_id: uuid.UUID, target: str, now: datetime | None = None) -> Incident:
    """Move the incident to `target` (detected to triaged, triaged to resolved) and stamp the matching time."""
    row = session.scalar(sa.select(Incident).where(Incident.id == incident_id).with_for_update())
    if row is None:
        raise TransitionNotFoundError(str(incident_id))
    if not can_transition(row.status, target):
        raise InvalidTransitionError(row.status, target)
    row.status = target
    setattr(row, "triaged_at" if target == TRIAGED else "resolved_at", now or datetime.now(UTC))
    session.flush()
    return row
