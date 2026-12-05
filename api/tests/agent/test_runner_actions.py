"""REL-71: the agent loop after approval: the next recommendation, no-longer-allowed expiry, ended holds, the hold rule
with an active hold, and decision 8 (rules sentence first, the model's wording fact-checked)."""

import uuid

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.agent.runner import AgentConfig, AgentRunner
from tests.agent.helpers import (
    Factory,
    FakeModel,
    actions,
    finalize_payments,
    make_hold,
    outage_incident,
    pending_for,
    row,
    run_steps,
    the_run,
)
from tests.routing.conftest import seed

pytestmark = pytest.mark.usefixtures("clean_holds")
GOOD = {"cause": "outage", "severity": "SEV2", "reasoning": "Every failure was an outage on Processor A."}
CONFIG = AgentConfig(poll_seconds=0.1, recheck_seconds=30, lease_seconds=60)


def runner(factory: Factory, model: FakeModel | None = None) -> AgentRunner:
    return AgentRunner(factory, model if model is not None else FakeModel(GOOD), CONFIG)


@pytest.fixture
def headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


def pending_kind(factory: Factory, run_id: uuid.UUID) -> tuple[str, uuid.UUID]:
    (action,) = [a for a in actions(factory, run_id) if a["status"] == "pending"]
    return action["kind"], action["id"]


def approve_pending(client: TestClient, headers: dict[str, str], factory: Factory, run_id: uuid.UUID) -> str:
    kind, action_id = pending_kind(factory, run_id)
    response = client.post(f"/agent/runs/{run_id}/actions/{action_id}/approve", headers=headers)
    assert response.status_code == 200, response.text
    return kind


def test_the_agent_recommends_triage_then_hold_then_redrive_then_resolve(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, a="avoided", b="preferred")
    agent = runner(factory)
    agent.tick()
    run_id = the_run(factory, incident)["id"]
    order = []
    for _ in range(2):
        order.append(approve_pending(client, headers, factory, run_id))
        assert the_run(factory, incident)["status"] == "running"  # the decision returned it for re-evaluation
        agent.tick()
    assert order == ["triage_incident", "hold_processor"]
    assert pending_kind(factory, run_id)[0] == "redrive_payments"  # a hold is active, so the hold rule stays quiet
    approve_pending(client, headers, factory, run_id)
    with factory.begin() as session:
        finalize_payments(session)  # the worker finished the re-driven payments
        session.execute(sa.text("UPDATE incidents SET recovered_at = now()"))
    agent.tick()
    assert pending_kind(factory, run_id)[0] == "resolve_incident"
    approve_pending(client, headers, factory, run_id)
    agent.tick()
    assert the_run(factory, incident)["status"] == "completed"
    assert row(factory, "SELECT status FROM incidents") == "resolved"


def test_the_hold_rule_does_not_fire_while_a_hold_is_active(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    make_hold(factory, "B")
    runner(factory).tick()
    run_id = the_run(factory, incident)["id"]
    assert pending_kind(factory, run_id)[0] == "redrive_payments"


def test_a_pending_action_that_is_no_longer_allowed_expires_on_the_next_poll(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    with factory.begin() as session:
        session.execute(sa.text("UPDATE incidents SET status = 'triaged', triaged_at = now()"))  # triaged by hand
    assert runner(factory).expire_actions() == 1
    stored = actions(factory, run_id)[0]
    assert stored["status"] == "expired" and "no longer allowed" in stored["decision_reason"]
    assert the_run(factory, incident)["status"] == "running"
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "decision" and "no longer allowed" in step["rationale"]


def test_a_pending_hold_expires_when_another_hold_becomes_active(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id, _ = pending_for(factory, incident, "hold_processor", {"processor": "A", "minutes": 10})
    assert runner(factory).expire_actions() == 0
    make_hold(factory, "B")
    assert runner(factory).expire_actions() == 1
    assert actions(factory, run_id)[0]["status"] == "expired"


def test_a_pending_redrive_expires_when_nothing_is_left_to_redrive(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", failures=3)
    run_id, _ = pending_for(factory, incident, "redrive_payments", {"payments": 3})
    with factory.begin() as session:
        finalize_payments(session)
    assert runner(factory).expire_actions() == 1
    assert actions(factory, run_id)[0]["status"] == "expired"


def test_an_allowed_pending_action_is_left_alone(factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id, _ = pending_for(factory, incident, "triage_incident")
    assert runner(factory).expire_actions() == 0
    assert actions(factory, run_id)[0]["status"] == "pending"


def test_a_hold_ends_on_time_the_loop_closes_it_and_notes_the_run(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged")
    run_id, action_id = pending_for(factory, incident, "hold_processor", {"processor": "A", "minutes": 10})
    ended = make_hold(factory, "A", minutes=10, started_minutes_ago=11, action_id=action_id)
    assert runner(factory).end_holds() == 1
    assert row(factory, "SELECT lifted_by FROM routing_holds WHERE id = :h", h=ended) == "expired"
    assert row(factory, "SELECT lifted_at IS NOT NULL FROM routing_holds WHERE id = :h", h=ended) is True
    notes = [s for s in run_steps(factory, run_id) if s["kind"] == "note"]
    assert len(notes) == 1 and "ended" in notes[0]["rationale"]
    assert runner(factory).end_holds() == 0  # nothing left to close
    make_hold(factory, "B")  # the single-active-hold index no longer blocks a new hold


def test_an_active_hold_is_not_closed_early(factory: Factory) -> None:
    make_hold(factory, "A", minutes=10)
    assert runner(factory).end_holds() == 0
    assert row(factory, "SELECT count(*) FROM routing_holds WHERE lifted_at IS NULL") == 1


# --- decision 8 -----------------------------------------------------------------------------------------------------


def run_with(factory: Factory, reasoning: str, **kwargs: object) -> tuple[dict, dict]:
    incident = outage_incident(factory, **kwargs)  # type: ignore[arg-type]
    runner(factory, FakeModel({**GOOD, "reasoning": reasoning})).tick()
    run = the_run(factory, incident)
    recommend = [s for s in run_steps(factory, run["id"]) if s["kind"] == "recommend"][-1]
    (action,) = actions(factory, run["id"])
    return recommend, action


def test_the_action_rationale_is_the_rules_sentence_and_agreeing_wording_is_kept_separately(factory: Factory) -> None:
    wording = "Every failure was an outage on Processor A, and failover moved traffic to Processor B."
    recommend, action = run_with(factory, wording)
    assert action["model_wording"] == wording
    assert action["rationale"] != wording and "triage" in action["rationale"].lower()
    assert recommend["fallback_reason"] is None and recommend["rationale"] == action["rationale"]
    assert recommend["output"]["model_wording"] == wording


def test_wording_that_contradicts_a_stored_fact_is_dropped_with_the_reason(factory: Factory) -> None:
    recommend, action = run_with(factory, "Processor A failed. Despite this, no failover occurred.")
    assert action["model_wording"] is None and "failover occurred" not in action["rationale"]
    assert recommend["fallback_reason"] == "reasoning_contradiction"
    assert recommend["output"]["contradicted"] == "failover"
    assert "model_wording" not in recommend["output"]


def test_a_model_that_is_down_leaves_no_wording(factory: Factory) -> None:
    incident = outage_incident(factory)
    runner(factory, FakeModel(raises="model_unreachable")).tick()
    (action,) = actions(factory, the_run(factory, incident)["id"])
    assert action["model_wording"] is None and action["rationale"]


def test_the_run_detail_exposes_the_wording(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    incident = outage_incident(factory)
    runner(factory).tick()
    run_id = the_run(factory, incident)["id"]
    (listed,) = client.get(f"/agent/runs/{run_id}", headers=headers).json()["actions"]
    assert listed["model_wording"] == GOOD["reasoning"]


def test_the_hold_effect_reaches_routing_through_the_whole_flow(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    from app.routing.router import decide_initial

    seed(factory, "B", routed=10)
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    runner(factory).tick()
    run_id = the_run(factory, incident)["id"]
    assert approve_pending(client, headers, factory, run_id) == "hold_processor"
    with factory() as session:
        assert decide_initial(session).reason == "held"
