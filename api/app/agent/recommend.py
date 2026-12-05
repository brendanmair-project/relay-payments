"""Recommendation (REL-70, ops-agent.md "Recommendation rules"): at most one allowlisted action, chosen by rules.

The four rules are evaluated in order and the first that applies wins; nothing applying gives a `note` step that says
why. The action is never chosen from model text. A pending action is created for the run, or the run's existing one is
reused (the partial unique index allows one pending action per run), so a restarted attempt never doubles it.

`hold_processor` also requires "no active hold" (ADR-0019 decision 3): `RunFacts.hold_active` reads `routing_holds`.
The action's `rationale` is always the rules sentence; the model's wording is stored apart in `model_wording`, and only
after the fact check in `app.agent.factcheck` (ADR-0019 decision 8).
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.agent.classify import ClassifyResult
from app.agent.factcheck import REASONING_CONTRADICTION, Wording, vet_wording
from app.agent.facts import RunFacts
from app.agent.store import append_step
from app.api.schemas import iso_utc
from app.db.models import AgentAction, AgentRun

PROPOSAL_MINUTES = 30  # a pending action expires this long after it is proposed
HOLD_MINUTES = 10
PREFERRED = "preferred"


@dataclass(frozen=True)
class Choice:
    kind: str | None
    params: dict[str, Any] = field(default_factory=dict)
    rule: str = ""
    rationale: str = ""
    skipped: list[str] = field(default_factory=list)  # kinds not recommended because a person rejected them lately
    note: str = ""  # the sentence that says so, for the step (the action's rationale stays the rules sentence)


def _other(processor: str) -> str:
    return "B" if processor == "A" else "A"


def _blocked(facts: RunFacts) -> dict[str, datetime]:
    """Kinds a person rejected inside the recommendation window (REL-72): kind -> when the window ends."""
    if facts.as_of is None:
        return {}
    window = timedelta(minutes=PROPOSAL_MINUTES)
    blocked: dict[str, datetime] = {}
    for kind in {*facts.rejected, *facts.lifted}:
        at = max(t for t in (facts.rejected.get(kind), facts.lifted.get(kind)) if t is not None)
        if facts.as_of - at < window:
            blocked[kind] = at + window
    return blocked


def choose(facts: RunFacts, severity: str) -> Choice:
    """The first applicable rule, skipping any kind a person rejected within the last PROPOSAL_MINUTES."""
    blocked = _blocked(facts)
    skipped: list[str] = []
    for candidate in _candidates(facts, severity):
        if candidate.kind in blocked:
            if candidate.kind not in skipped:
                skipped.append(candidate.kind)
            continue
        if candidate.kind is None and skipped:
            sentence = _skipped_sentence(skipped, blocked, facts)
            return Choice(None, rule="none", rationale=f"{sentence} {candidate.rationale}", skipped=skipped)
        return replace(candidate, skipped=skipped, note=_skipped_sentence(skipped, blocked, facts) if skipped else "")
    return Choice(None, rule="none", rationale=_skipped_sentence(skipped, blocked, facts), skipped=skipped)


def _skipped_sentence(skipped: list[str], blocked: dict[str, datetime], facts: RunFacts) -> str:
    kinds = " and ".join(skipped)
    until = max(blocked[k] for k in skipped)
    lifted_at, rejected_at = facts.lifted.get("hold_processor"), facts.rejected.get("hold_processor")
    if skipped == ["hold_processor"] and lifted_at is not None and (rejected_at is None or lifted_at >= rejected_at):
        return (
            f"A person lifted the hold early, so hold_processor is not recommended again for {PROPOSAL_MINUTES} "
            f"minutes (until {iso_utc(until)})."
        )
    return (
        f"A person rejected {kinds}, so it is not recommended again for {PROPOSAL_MINUTES} minutes "
        f"(until {iso_utc(until)})."
    )


def _candidates(facts: RunFacts, severity: str) -> Iterator[Choice]:
    """Every rule that applies, in order; the last is the "nothing applies" answer when no rule does."""
    if facts.status == "detected":
        yield Choice("triage_incident", {}, "detected", "The incident is detected, so the first step is to triage it.")
        yield Choice(None, rule="none", rationale="The incident is detected; triaging it is the only next step.")
        return
    if facts.status != "triaged":
        yield Choice(None, rule="none", rationale="The incident is resolved, so there is nothing more to recommend.")
        return
    if (
        facts.processor is not None
        and not facts.recovery_recorded
        and facts.other_state == PREFERRED
        and not facts.hold_active
        and severity in ("SEV1", "SEV2")
    ):
        p, o = facts.processor, _other(facts.processor)
        yield Choice(
            "hold_processor",
            {"processor": p, "minutes": HOLD_MINUTES},
            "hold",
            f"Processor {p} has no recorded recovery and Processor {o} is preferred, so hold {p} for {HOLD_MINUTES} "
            f"minutes and send new payments to {o}. A held processor gets no traffic, so its recovery cannot be "
            "recorded until the hold ends.",
        )
    if facts.redrivable > 0:
        n = facts.redrivable
        yield Choice(
            "redrive_payments",
            {"payments": n},
            "redrive",
            f"{n} linked {'payment' if n == 1 else 'payments'} can still be re-driven, so re-drive them now.",
        )
    if facts.recovery_recorded and facts.redrivable == 0:
        yield Choice(
            "resolve_incident",
            {},
            "resolve",
            "Recovery is recorded and no linked payment is left to re-drive, so the incident can be resolved.",
        )
    yield Choice(None, rule="none", rationale=_why_nothing(facts, severity))


def _why_nothing(facts: RunFacts, severity: str) -> str:
    reasons = ["recovery is not recorded", "no linked payment can be re-driven"]
    if facts.processor is None:
        reasons.append("the incident names no processor to hold")
    elif facts.other_state != PREFERRED:
        reasons.append(f"the other processor is not preferred (it is {facts.other_state or 'unknown'})")
    elif facts.hold_active:
        reasons.append("a hold is already active")
    elif severity == "SEV3":
        reasons.append("severity is SEV3, below the hold threshold")
    return "Triaged, and no rule applies yet: " + ", ".join(reasons) + ". The agent checks again later."


def write_recommendation(
    session: Session,
    run_id: uuid.UUID,
    attempt: int,
    facts: RunFacts,
    result: ClassifyResult,
    now: datetime,
    duration_ms: int,
) -> uuid.UUID | None:
    """Write the `recommend` (or `note`) step and the pending action in the caller's transaction.

    Raises StaleAttemptError or RunNotFoundError (from the step write) before the action is stored.
    """
    session.execute(sa.select(AgentRun.id).where(AgentRun.id == run_id).with_for_update())
    choice = choose(facts, result.severity)
    existing = session.execute(
        sa.select(AgentAction.id, AgentAction.kind, AgentAction.params, AgentAction.expires_at).where(
            AgentAction.run_id == run_id, AgentAction.status == "pending"
        )
    ).one_or_none()
    # ADR-0019 decision 8: the rationale is always the rules sentence; the model's wording is kept apart, and only
    # when it contradicts no stored fact.
    wording = vet_wording(facts, result) if choice.kind and existing is None else Wording()
    common: dict[str, Any] = {
        "source": "rules",
        "fallback_reason": REASONING_CONTRADICTION if wording.contradicted else result.fallback_reason,
        "confidence": result.confidence,
        "duration_ms": duration_ms,
    }
    inputs = {"severity": result.severity, "cause": result.cause, "status": facts.status}
    rationale = choice.rationale  # the action keeps the rules sentence; the step adds why a kind was skipped
    step_rationale = f"{rationale} {choice.note}" if choice.note else rationale
    skipped_output: dict[str, Any] = {"skipped_rejected": choice.skipped} if choice.skipped else {}
    wording_output: dict[str, Any] = {}
    if wording.text is not None:
        wording_output = {"model_wording": wording.text, "model": wording.model}
    elif wording.contradicted is not None:
        wording_output = {"contradicted": wording.contradicted}
    if existing is not None:
        append_step(
            session,
            run_id,
            attempt,
            "recommend",
            rationale=step_rationale or "A recommendation is already waiting for a decision.",
            inputs=inputs,
            output={
                "action": existing.kind,
                "action_id": str(existing.id),
                "params": existing.params,
                "reused": True,
                "expires_at": iso_utc(existing.expires_at),
            },
            **common,
        )
        return uuid.UUID(str(existing.id))
    if choice.kind is None:
        append_step(
            session,
            run_id,
            attempt,
            "note",
            rationale=choice.rationale,
            inputs=inputs,
            output={"action": None, "reason": choice.rationale, **skipped_output},
            **common,
        )
        return None
    action_id = uuid.uuid4()
    expires_at = now + timedelta(minutes=PROPOSAL_MINUTES)
    append_step(
        session,
        run_id,
        attempt,
        "recommend",
        rationale=step_rationale,
        inputs=inputs,
        output={
            "action": choice.kind,
            "action_id": str(action_id),
            "params": choice.params,
            "rule": choice.rule,
            "reused": False,
            "expires_at": iso_utc(expires_at),
            **skipped_output,
            **wording_output,
        },
        **common,
    )
    session.execute(
        sa.insert(AgentAction).values(
            id=action_id,
            run_id=run_id,
            kind=choice.kind,
            params=choice.params,
            status="pending",
            rationale=rationale,
            confidence=result.confidence,
            proposed_at=now,
            expires_at=expires_at,
            model_wording=wording.text,
        )
    )
    return action_id
