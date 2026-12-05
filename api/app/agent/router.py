"""Agent run endpoints (REL-69 reads, REL-71 approve and reject; api-contract.md). The API key (401) is checked by the
middleware in app.main."""

import uuid
from typing import Annotated, Any, Literal

import sqlalchemy as sa
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy.orm import Session, sessionmaker

from app.agent import actions as action_service
from app.api.schemas import iso_utc
from app.db.models import AgentAction, AgentRun, AgentStep
from app.errors import ApiError

router = APIRouter()

RunStatus = Literal["running", "waiting", "completed", "failed"]
FINAL_RUN_STATUSES = ("completed", "failed")
LIST_LIMIT = 100


class AgentRunResponse(BaseModel):
    id: str
    incident_id: str
    status: str
    is_final: bool
    attempt: int
    lease_expires_at: str | None
    severity: str | None
    cause: str | None
    confidence: str | None
    started_at: str
    finished_at: str | None


class AgentRunListItem(AgentRunResponse):
    step_count: int
    pending_action_count: int


class AgentStepResponse(BaseModel):
    seq: int
    attempt: int
    kind: str
    inputs: dict[str, Any]
    output: dict[str, Any]
    rationale: str
    source: str
    model: str | None
    fallback_reason: str | None
    confidence: str | None
    duration_ms: int
    created_at: str


class AgentActionResponse(BaseModel):
    id: str
    kind: str
    params: dict[str, Any]
    status: str
    is_final: bool
    rationale: str
    confidence: str
    proposed_at: str
    expires_at: str
    decided_at: str | None
    decided_by: str | None
    decision_reason: str | None
    executed_at: str | None
    result: dict[str, Any] | None
    model_wording: str | None


class ApproveRequest(BaseModel):
    decided_by: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)] = "console"


class RejectRequest(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class AgentRunListResponse(BaseModel):
    items: list[AgentRunListItem]


class AgentRunDetailResponse(AgentRunResponse):
    steps: list[AgentStepResponse]
    actions: list[AgentActionResponse]


def _iso(moment: Any) -> str | None:
    return iso_utc(moment) if moment is not None else None


def _run(row: AgentRun) -> AgentRunResponse:
    return AgentRunResponse(
        id=str(row.id),
        incident_id=str(row.incident_id),
        status=row.status,
        is_final=row.status in FINAL_RUN_STATUSES,
        attempt=row.attempt,
        lease_expires_at=_iso(row.lease_expires_at),
        severity=row.severity,
        cause=row.cause,
        confidence=row.confidence,
        started_at=iso_utc(row.started_at),
        finished_at=_iso(row.finished_at),
    )


@router.get(
    "/agent/runs",
    response_model=AgentRunListResponse,
    summary="List agent runs, newest first",
    description="At most 100 runs, newest `started_at` first, filtered by `incident_id` and `status`. Each carries "
    "`is_final` (true for `completed` and `failed`), `step_count` and `pending_action_count` (actions still "
    "`pending`; executed, failed, rejected and expired ones are final and not counted).",
)
def list_runs(
    request: Request,
    incident_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[RunStatus | None, Query()] = None,
) -> AgentRunListResponse:
    steps = sa.select(sa.func.count()).select_from(AgentStep).where(AgentStep.run_id == AgentRun.id).scalar_subquery()
    pending = (
        sa.select(sa.func.count())
        .select_from(AgentAction)
        .where(AgentAction.run_id == AgentRun.id, AgentAction.status == "pending")
        .scalar_subquery()
    )
    query = sa.select(AgentRun, steps, pending).order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
    if incident_id is not None:
        query = query.where(AgentRun.incident_id == incident_id)
    if status is not None:
        query = query.where(AgentRun.status == status)
    with Session(request.app.state.engine) as session:
        rows = session.execute(query.limit(LIST_LIMIT)).all()
        return AgentRunListResponse(
            items=[
                AgentRunListItem(**_run(run).model_dump(), step_count=step_count, pending_action_count=pending_count)
                for run, step_count, pending_count in rows
            ]
        )


@router.get(
    "/agent/runs/{run_id}",
    response_model=AgentRunDetailResponse,
    summary="Get one agent run with its steps and actions",
    description="The run, its `steps` in `seq` order and all its `actions`. `after_seq=n` returns only steps with "
    "`seq` greater than n, so a viewer can poll cheaply; it must be 0 or more. An unknown run is 404.",
)
def get_run(
    run_id: str, request: Request, after_seq: Annotated[int | None, Query(ge=0)] = None
) -> AgentRunDetailResponse:
    try:
        rid = uuid.UUID(run_id)
        if len(run_id) != 36:  # UUID() also accepts braces, urn: prefixes and bare hex
            raise ValueError(run_id)
    except ValueError:
        raise ApiError(404, "not_found", "agent run not found") from None
    with Session(request.app.state.engine) as session:
        run = session.get(AgentRun, rid)
        if run is None:
            raise ApiError(404, "not_found", "agent run not found")
        step_query = sa.select(AgentStep).where(AgentStep.run_id == rid).order_by(AgentStep.seq)
        if after_seq is not None:
            step_query = step_query.where(AgentStep.seq > after_seq)
        steps = session.scalars(step_query).all()
        actions = session.scalars(
            sa.select(AgentAction).where(AgentAction.run_id == rid).order_by(AgentAction.proposed_at, AgentAction.id)
        ).all()
        return AgentRunDetailResponse(
            **_run(run).model_dump(),
            steps=[
                AgentStepResponse(
                    seq=s.seq,
                    attempt=s.attempt,
                    kind=s.kind,
                    inputs=s.inputs,
                    output=s.output,
                    rationale=s.rationale,
                    source=s.source,
                    model=s.model,
                    fallback_reason=s.fallback_reason,
                    confidence=s.confidence,
                    duration_ms=s.duration_ms,
                    created_at=iso_utc(s.created_at),
                )
                for s in steps
            ],
            actions=[_action(a) for a in actions],
        )


def _action(a: AgentAction) -> AgentActionResponse:
    return AgentActionResponse(
        id=str(a.id),
        kind=a.kind,
        params=a.params,
        status=a.status,
        is_final=a.status != "pending",
        rationale=a.rationale,
        confidence=a.confidence,
        proposed_at=iso_utc(a.proposed_at),
        expires_at=iso_utc(a.expires_at),
        decided_at=_iso(a.decided_at),
        decided_by=a.decided_by,
        decision_reason=a.decision_reason,
        executed_at=_iso(a.executed_at),
        result=a.result,
        model_wording=a.model_wording,
    )


def _id(raw: str, what: str) -> uuid.UUID:
    try:
        value = uuid.UUID(raw)
        if len(raw) != 36:  # UUID() also accepts braces, urn: prefixes and bare hex
            raise ValueError(raw)
    except ValueError:
        raise ApiError(404, "not_found", f"{what} not found") from None
    return value


def _decided(request: Request, action_id: uuid.UUID) -> AgentActionResponse:
    with Session(request.app.state.engine) as session:
        row = session.get(AgentAction, action_id)
        assert row is not None
        return _action(row)


@router.post(
    "/agent/runs/{run_id}/actions/{action_id}/approve",
    response_model=AgentActionResponse,
    summary="Approve a pending action and run it",
    description="Only a `pending` action is accepted. It runs once, only if it is on the ADR-0019 allowlist and its "
    "conditions still hold, and the response is the action as `executed` with its `result`. Not pending is 409 "
    "`action_not_pending` (so a retried approval changes nothing); past `expires_at` or no longer allowed is 409 "
    "`action_expired` (the action is set `expired`); a kind off the allowlist is 409 `action_not_allowed`; an "
    "effect that raised is 409 `action_failed` (the action is set `failed` and its changes are rolled back). "
    "`decided_by` defaults to `console`.",
)
def approve_action(
    run_id: str, action_id: str, request: Request, body: ApproveRequest | None = None
) -> AgentActionResponse:
    rid, aid = _id(run_id, "agent run"), _id(action_id, "agent action")
    factory = sessionmaker(request.app.state.engine, expire_on_commit=False)
    action_service.approve(factory, rid, aid, (body or ApproveRequest()).decided_by)
    return _decided(request, aid)


@router.post(
    "/agent/runs/{run_id}/actions/{action_id}/reject",
    response_model=AgentActionResponse,
    summary="Reject a pending action",
    description="Only a `pending` action is accepted; nothing runs. `reason` (1 to 500 characters) is required and "
    "stored as `decision_reason`. Not pending is 409 `action_not_pending`.",
)
def reject_action(run_id: str, action_id: str, body: RejectRequest, request: Request) -> AgentActionResponse:
    rid, aid = _id(run_id, "agent run"), _id(action_id, "agent action")
    factory = sessionmaker(request.app.state.engine, expire_on_commit=False)
    action_service.reject(factory, rid, aid, body.reason)
    return _decided(request, aid)
