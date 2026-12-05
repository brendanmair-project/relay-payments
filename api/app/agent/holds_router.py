"""Routing hold endpoints (REL-71, api-contract.md). The API key (401) is checked by the middleware in app.main."""

import uuid
from datetime import datetime
from typing import Annotated

import sqlalchemy as sa
from fastapi import APIRouter, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Session

from app.agent.actions import CONSOLE, note_hold_ended
from app.api.schemas import iso_utc
from app.db.models import RoutingHold
from app.errors import ApiError

router = APIRouter()

ENDED_LIMIT = 20


class HoldResponse(BaseModel):
    id: str
    processor: str
    starts_at: str
    ends_at: str
    lifted_at: str | None
    lifted_by: str | None
    action_id: str | None
    created_at: str
    is_active: bool


class HoldListResponse(BaseModel):
    active: list[HoldResponse]
    ended: list[HoldResponse]


class LiftRequest(BaseModel):
    lifted_by: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] = CONSOLE


def _hold(row: RoutingHold, active: bool) -> HoldResponse:
    return HoldResponse(
        id=str(row.id),
        processor=row.processor,
        starts_at=iso_utc(row.starts_at),
        ends_at=iso_utc(row.ends_at),
        lifted_at=iso_utc(row.lifted_at) if row.lifted_at else None,
        lifted_by=row.lifted_by,
        action_id=str(row.action_id) if row.action_id else None,
        created_at=iso_utc(row.created_at),
        is_active=active,
    )


def _is_active(row: RoutingHold, now: datetime) -> bool:
    return row.lifted_at is None and row.ends_at > now


@router.get(
    "/routing/holds",
    response_model=HoldListResponse,
    summary="List routing holds",
    description="`active` holds (open and not past `ends_at`; at most one) and the last 20 `ended` ones, most recently "
    "ended first. A hold ends by time, or early when lifted.",
)
def list_holds(request: Request) -> HoldListResponse:
    with Session(request.app.state.engine) as session:
        now = session.execute(sa.select(sa.func.now())).scalar_one()
        active_condition = sa.and_(RoutingHold.lifted_at.is_(None), RoutingHold.ends_at > now)
        active = session.scalars(
            sa.select(RoutingHold).where(active_condition).order_by(RoutingHold.starts_at.desc())
        ).all()
        ended = session.scalars(
            sa.select(RoutingHold)
            .where(~active_condition)
            .order_by(sa.func.coalesce(RoutingHold.lifted_at, RoutingHold.ends_at).desc(), RoutingHold.id)
            .limit(ENDED_LIMIT)
        ).all()
        return HoldListResponse(active=[_hold(h, True) for h in active], ended=[_hold(h, False) for h in ended])


@router.post(
    "/routing/holds/{hold_id}/lift",
    response_model=HoldResponse,
    summary="Lift an active hold early",
    description="Ends an active hold now and records `lifted_by` (default `console`). An unknown hold is 404; one "
    "that is not active (already lifted, or past its end) is 409 `hold_not_active`.",
)
def lift_hold(hold_id: str, request: Request, body: LiftRequest | None = None) -> HoldResponse:
    try:
        hid = uuid.UUID(hold_id)
        if len(hold_id) != 36:  # UUID() also accepts braces, urn: prefixes and bare hex
            raise ValueError(hold_id)
    except ValueError:
        raise ApiError(404, "not_found", "routing hold not found") from None
    by = (body or LiftRequest()).lifted_by
    with Session(request.app.state.engine) as session, session.begin():
        row = session.scalar(sa.select(RoutingHold).where(RoutingHold.id == hid).with_for_update())
        if row is None:
            raise ApiError(404, "not_found", "routing hold not found")
        now = session.execute(sa.select(sa.func.now())).scalar_one()
        if not _is_active(row, now):
            raise ApiError(409, "hold_not_active", "the hold is not active")
        row.lifted_at, row.lifted_by = now, by
        session.flush()
        note_hold_ended(
            session,
            row.action_id,
            f"The hold on Processor {row.processor} was lifted early by {by}.",
            {"hold_id": str(row.id), "processor": row.processor, "lifted_by": by},
        )
        return _hold(row, False)
