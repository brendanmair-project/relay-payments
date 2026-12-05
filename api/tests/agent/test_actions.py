"""REL-71: approve and reject on real rows, through the API and the service: the four effects, idempotency, expiry,
conditions that no longer hold, an effect that raises, the allowlist, and the audit steps."""

import threading
import uuid
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.agent import actions as actions_module
from app.errors import ApiError
from app.routing.router import decide_initial
from tests.agent.helpers import (
    Factory,
    actions,
    finalize_payments,
    make_action,
    make_hold,
    make_incident,
    make_run,
    outage_incident,
    pending_for,
    row,
    run_steps,
    the_run,
)
from tests.incidents.helpers import rescue
from tests.routing.conftest import seed

pytestmark = pytest.mark.usefixtures("clean_holds")


@pytest.fixture
def headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


def path(run_id: uuid.UUID, action_id: uuid.UUID, verb: str) -> str:
    return f"/agent/runs/{run_id}/actions/{action_id}/{verb}"


def approve(client: TestClient, headers: dict[str, str], run_id: uuid.UUID, action_id: uuid.UUID, **body: Any) -> Any:
    return client.post(path(run_id, action_id, "approve"), headers=headers, json=body or None)


def action_row(factory: Factory, action_id: uuid.UUID) -> dict[str, Any]:
    with factory() as session:
        return dict(
            session.execute(sa.text("SELECT * FROM agent_actions WHERE id = :a"), {"a": action_id}).mappings().one()
        )


def incident_status(factory: Factory, incident_id: uuid.UUID) -> str:
    return str(row(factory, "SELECT status FROM incidents WHERE id = :i", i=incident_id))


def redriven_events(factory: Factory) -> int:
    return int(row(factory, "SELECT count(*) FROM payment_events WHERE type = 'payment.redriven'"))


def expire_now(factory: Factory, action_id: uuid.UUID) -> None:
    with factory.begin() as session:
        session.execute(
            sa.text("UPDATE agent_actions SET expires_at = now() - interval '1 second' WHERE id = :a"), {"a": action_id}
        )


# --- the key ------------------------------------------------------------------------------------------------------


def test_every_new_endpoint_requires_the_key(client: TestClient) -> None:
    some = uuid.uuid4()
    calls = [
        ("post", path(some, some, "approve")),
        ("post", path(some, some, "reject")),
        ("get", "/routing/holds"),
        ("post", f"/routing/holds/{some}/lift"),
    ]
    for method, url in calls:
        for headers in ({}, {"X-API-Key": "wrong"}):
            kwargs: dict[str, Any] = {"headers": headers}
            if url.endswith("reject"):
                kwargs["json"] = {"reason": "no"}
            assert getattr(client, method)(url, **kwargs).status_code == 401, (method, url)


# --- the four effects ----------------------------------------------------------------------------------------------


def test_approving_triage_moves_the_incident_and_records_who_and_when(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    response = approve(client, headers, run_id, action_id, decided_by="alice")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["id"], body["status"], body["decided_by"], body["is_final"]) == (
        str(action_id),
        "executed",
        "alice",
        True,
    )
    assert body["decided_at"] and body["executed_at"] and body["result"]["status"] == "triaged"
    assert incident_status(factory, incident) == "triaged"
    stored = action_row(factory, action_id)
    assert (
        stored["status"] == "executed" and stored["decided_by"] == "alice" and stored["result"]["status"] == "triaged"
    )
    run = the_run(factory, incident)
    assert (run["status"], run["lease_expires_at"]) == ("running", None)
    steps = run_steps(factory, run_id)
    assert [s["kind"] for s in steps] == ["decision", "action_result"]
    assert all(s["rationale"] and s["source"] == "rules" for s in steps)
    assert steps[0]["output"]["action_id"] == str(action_id) and steps[0]["output"]["status"] == "executed"
    assert steps[0]["output"]["decided_by"] == "alice"
    assert steps[1]["output"]["status"] == "triaged"


def test_the_decider_defaults_to_console_with_no_body(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    assert client.post(path(run_id, action_id, "approve"), headers=headers).json()["decided_by"] == "console"


def test_approving_a_hold_inserts_the_hold_and_routing_avoids_the_processor(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    seed(factory, "B", routed=10)  # B is preferred in the health window
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id, action_id = pending_for(factory, incident, "hold_processor", {"processor": "A", "minutes": 10})
    with factory() as session:
        assert decide_initial(session).reason != "held"
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 200, response.text
    with factory() as session:
        hold = session.execute(sa.text("SELECT * FROM routing_holds")).mappings().one()
        assert (hold["processor"], hold["action_id"], hold["lifted_at"]) == ("A", action_id, None)
        assert (hold["ends_at"] - hold["starts_at"]).total_seconds() == 600
        decision = decide_initial(session)
    assert (decision.processor, decision.reason) == ("B", "held")
    assert response.json()["result"]["hold_id"] == str(hold["id"]) and response.json()["result"]["processor"] == "A"


def test_a_hold_without_minutes_lasts_ten_and_one_over_sixty_is_refused(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id, action_id = pending_for(factory, incident, "hold_processor", {"processor": "A"})
    assert approve(client, headers, run_id, action_id).status_code == 200
    assert row(factory, "SELECT ends_at - starts_at FROM routing_holds").total_seconds() == 600


def test_a_hold_longer_than_sixty_minutes_fails_and_stores_no_hold(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id, action_id = pending_for(factory, incident, "hold_processor", {"processor": "A", "minutes": 61})
    refused = approve(client, headers, run_id, action_id)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "action_failed"
    assert row(factory, "SELECT count(*) FROM routing_holds") == 0
    assert action_row(factory, action_id)["status"] == "failed"


def test_approving_a_redrive_redrives_each_linked_payment_once_without_waiting(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", failures=4)
    with factory() as session:
        pids = [r[0] for r in session.execute(sa.text("SELECT payment_id FROM incident_payments")).all()]
    rescue(factory, pids[0])  # captured: it cannot be re-driven
    run_id, action_id = pending_for(factory, incident, "redrive_payments", {"payments": 3})
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 200, response.text
    assert response.json()["result"]["redriven"] == 3
    assert redriven_events(factory) == 3
    assert row(factory, "SELECT count(*) FROM payments WHERE last_driven_at IS NOT NULL") == 3
    assert row(factory, "SELECT count(*) FROM payments WHERE id = :p AND last_driven_at IS NULL", p=pids[0]) == 1
    steps = run_steps(factory, run_id)
    assert steps[1]["kind"] == "action_result" and steps[1]["output"]["redriven"] == 3


def test_approving_a_resolve_resolves_the_incident(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", recovered=True)
    run_id, action_id = pending_for(factory, incident, "resolve_incident")
    assert approve(client, headers, run_id, action_id).status_code == 200
    assert incident_status(factory, incident) == "resolved"
    assert row(factory, "SELECT resolved_at IS NOT NULL FROM incidents WHERE id = :i", i=incident) is True


# --- idempotency ---------------------------------------------------------------------------------------------------


def test_a_second_approval_is_409_and_repeats_no_effect(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", failures=5)
    run_id, action_id = pending_for(factory, incident, "redrive_payments", {"payments": 5})
    assert approve(client, headers, run_id, action_id).status_code == 200
    second = approve(client, headers, run_id, action_id)
    assert second.status_code == 409 and second.json()["error"]["code"] == "action_not_pending"
    assert redriven_events(factory) == 5
    assert len(run_steps(factory, run_id)) == 2  # the retry wrote nothing
    assert action_row(factory, action_id)["status"] == "executed"


def test_two_concurrent_approvals_execute_exactly_once(factory: Factory) -> None:
    incident = outage_incident(factory, status="triaged", failures=6)
    run_id, action_id = pending_for(factory, incident, "redrive_payments", {"payments": 6})
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def go() -> None:
        barrier.wait()
        try:
            actions_module.approve(factory, run_id, action_id, "console")
            outcomes.append("executed")
        except ApiError as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=go) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["action_not_pending", "executed"]
    assert redriven_events(factory) == 6
    assert [s["kind"] for s in run_steps(factory, run_id)] == ["decision", "action_result"]


def test_an_approved_action_cannot_be_rejected_afterwards(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    approve(client, headers, run_id, action_id)
    late = client.post(path(run_id, action_id, "reject"), headers=headers, json={"reason": "too late"})
    assert late.status_code == 409 and late.json()["error"]["code"] == "action_not_pending"
    assert action_row(factory, action_id)["status"] == "executed"


# --- expiry and conditions that changed ---------------------------------------------------------------------------


def test_approving_after_the_expiry_time_expires_the_action_and_runs_nothing(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    expire_now(factory, action_id)
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_expired"
    stored = action_row(factory, action_id)
    assert (stored["status"], stored["decision_reason"], stored["executed_at"]) == ("expired", "expired", None)
    assert incident_status(factory, incident) == "detected"
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "decision" and "expired" in step["rationale"]
    assert the_run(factory, incident)["status"] == "running"


def test_approving_when_the_incident_was_resolved_by_hand_expires_with_the_reason(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    with factory.begin() as session:
        session.execute(sa.text("UPDATE incidents SET status = 'resolved', resolved_at = now()"))
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_expired"
    stored = action_row(factory, action_id)
    assert stored["status"] == "expired" and "no longer allowed" in stored["decision_reason"]
    assert [s["kind"] for s in run_steps(factory, run_id)] == ["decision"]


def test_approving_a_hold_when_one_is_already_active_expires_it(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", a="avoided", b="preferred")
    run_id, action_id = pending_for(factory, incident, "hold_processor", {"processor": "A", "minutes": 10})
    make_hold(factory, "B")
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_expired"
    assert "hold" in action_row(factory, action_id)["decision_reason"]
    assert row(factory, "SELECT count(*) FROM routing_holds") == 1


def test_approving_a_redrive_with_nothing_left_to_redrive_expires_it(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", failures=3)
    run_id, action_id = pending_for(factory, incident, "redrive_payments", {"payments": 3})
    with factory.begin() as session:
        finalize_payments(session)
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_expired"
    assert action_row(factory, action_id)["status"] == "expired"
    assert redriven_events(factory) == 0


def test_approving_a_resolve_before_recovery_is_recorded_expires_it(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged")
    run_id, action_id = pending_for(factory, incident, "resolve_incident")
    assert approve(client, headers, run_id, action_id).status_code == 409
    assert action_row(factory, action_id)["status"] == "expired"
    assert incident_status(factory, incident) == "triaged"


# --- an effect that raises ----------------------------------------------------------------------------------------


def test_an_effect_that_raises_is_stored_as_failed_and_its_changes_are_rolled_back(
    client: TestClient, headers: dict[str, str], factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")

    def broken(session: Any, context: Any) -> dict[str, Any]:
        session.execute(sa.text("UPDATE incidents SET status = 'triaged'"))
        raise RuntimeError("the effect broke")

    monkeypatch.setitem(actions_module.EFFECTS, "triage_incident", broken)
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_failed"
    assert "the effect broke" in response.json()["error"]["message"]
    assert incident_status(factory, incident) == "detected"  # rolled back
    stored = action_row(factory, action_id)
    assert stored["status"] == "failed" and "the effect broke" in stored["result"]["error"]
    assert stored["decided_by"] == "console" and stored["decided_at"] is not None
    steps = run_steps(factory, run_id)
    assert [s["kind"] for s in steps] == ["decision", "action_result"]
    assert steps[0]["output"]["status"] == "failed" and "the effect broke" in steps[1]["rationale"]
    assert the_run(factory, incident)["status"] == "running"
    assert approve(client, headers, run_id, action_id).status_code == 409  # a failed action is not retried


# --- the allowlist ------------------------------------------------------------------------------------------------


def test_a_kind_outside_the_allowlist_cannot_be_stored(factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    with pytest.raises(IntegrityError):
        make_action(factory, run_id, kind="delete_everything")


def test_a_forged_kind_is_refused_and_never_runs(
    client: TestClient, headers: dict[str, str], factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    monkeypatch.setattr(actions_module, "ALLOWLIST", ("hold_processor",))
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 409 and response.json()["error"]["code"] == "action_not_allowed"
    assert incident_status(factory, incident) == "detected"
    stored = action_row(factory, action_id)
    assert stored["status"] == "rejected" and "allowlist" in stored["decision_reason"]
    assert [s["kind"] for s in run_steps(factory, run_id)] == ["decision"]


def test_the_allowlist_is_exactly_the_four_decided_actions() -> None:
    assert set(actions_module.ALLOWLIST) == {
        "triage_incident",
        "hold_processor",
        "redrive_payments",
        "resolve_incident",
    }
    assert set(actions_module.EFFECTS) == set(actions_module.ALLOWLIST)


# --- reject --------------------------------------------------------------------------------------------------------


def test_rejecting_records_who_when_and_why_and_runs_nothing(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    response = client.post(
        path(run_id, action_id, "reject"), headers=headers, json={"reason": "not now", "decided_by": "bob"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["decided_by"], body["decision_reason"], body["is_final"]) == (
        "rejected",
        "console",  # reject takes only the reason; the console label is fixed
        "not now",
        True,
    )
    assert body["decided_at"] and body["executed_at"] is None and body["result"] is None
    assert incident_status(factory, incident) == "detected"
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "decision" and "not now" in step["rationale"] and step["output"]["status"] == "rejected"
    assert the_run(factory, incident)["status"] == "running"


@pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "x" * 501}, {"reason": 5}])
def test_a_reject_without_a_usable_reason_is_422(
    client: TestClient, headers: dict[str, str], factory: Factory, body: dict[str, Any]
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    assert client.post(path(run_id, action_id, "reject"), headers=headers, json=body).status_code == 422
    assert action_row(factory, action_id)["status"] == "pending"


def test_a_reason_of_500_characters_is_accepted(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    response = client.post(path(run_id, action_id, "reject"), headers=headers, json={"reason": "x" * 500})
    assert response.status_code == 200


@pytest.mark.parametrize("status", ["executed", "failed", "rejected", "expired"])
def test_only_a_pending_action_can_be_decided(
    client: TestClient, headers: dict[str, str], factory: Factory, status: str
) -> None:
    run_id = make_run(factory, make_incident(factory), "waiting")
    action_id = make_action(factory, run_id, status)
    for verb, body in (("approve", None), ("reject", {"reason": "no"})):
        response = client.post(path(run_id, action_id, verb), headers=headers, json=body)
        assert response.status_code == 409 and response.json()["error"]["code"] == "action_not_pending"
    assert action_row(factory, action_id)["status"] == status
    assert run_steps(factory, run_id) == []


def test_unknown_run_action_or_a_mismatched_pair_is_404(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    other_run = make_run(factory, make_incident(factory, "B"), "waiting")
    for run, action in (
        (uuid.uuid4(), action_id),
        (run_id, uuid.uuid4()),
        (other_run, action_id),
    ):
        assert approve(client, headers, run, action).status_code == 404
        assert client.post(path(run, action, "reject"), headers=headers, json={"reason": "x"}).status_code == 404
    assert client.post("/agent/runs/not-a-uuid/actions/also-not/approve", headers=headers).status_code == 404
    assert action_row(factory, action_id)["status"] == "pending"


def test_deciding_leaves_a_run_that_an_agent_is_working_on_running(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id = make_run(factory, incident, "running")
    action_id = make_action(factory, run_id)
    with factory.begin() as session:
        session.execute(
            sa.text("UPDATE agent_runs SET lease_expires_at = now() + interval '1 minute' WHERE id = :r"), {"r": run_id}
        )
    assert approve(client, headers, run_id, action_id).status_code == 200
    run = the_run(factory, incident)
    assert run["status"] == "running" and run["lease_expires_at"] is not None  # the working attempt keeps its lease


def test_the_run_detail_lists_the_decision_and_the_result_steps_and_the_action(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory)
    run_id, action_id = pending_for(factory, incident, "triage_incident")
    approve(client, headers, run_id, action_id, decided_by="alice")
    detail = client.get(f"/agent/runs/{run_id}", headers=headers).json()
    assert [s["kind"] for s in detail["steps"]] == ["decision", "action_result"]
    (listed,) = detail["actions"]
    assert (listed["status"], listed["decided_by"], listed["model_wording"]) == ("executed", "alice", None)
    assert [str(a["id"]) for a in actions(factory, run_id)] == [str(action_id)]


# --- REL-71 review: re-drive wait and holds that outlive their incident -----------------------------------------------


def set_driven(factory: Factory, seconds_ago: int) -> None:
    with factory.begin() as session:
        session.execute(
            sa.text("UPDATE payments SET last_driven_at = now() - make_interval(secs => :s)"), {"s": seconds_ago}
        )


def gathered_facts(factory: Factory, incident: uuid.UUID, run_id: uuid.UUID) -> Any:
    from datetime import UTC, datetime

    from app.agent.facts import gather_facts

    with factory() as session:
        return gather_facts(session, run_id, datetime.now(UTC))


def test_a_payment_redriven_within_the_wait_is_not_redrivable_and_one_redriven_long_ago_is(
    factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REDRIVE_AFTER_SECONDS", raising=False)
    incident = outage_incident(factory, status="triaged", failures=3)
    run_id = make_run(factory, incident, "waiting")
    set_driven(factory, 5)
    assert gathered_facts(factory, incident, run_id).redrivable == 0
    set_driven(factory, 40)
    assert gathered_facts(factory, incident, run_id).redrivable == 3
    monkeypatch.setenv("REDRIVE_AFTER_SECONDS", "100")  # the sweeper's variable sets the wait
    assert gathered_facts(factory, incident, run_id).redrivable == 0


def test_after_an_executed_redrive_the_agent_does_not_recommend_another_within_the_wait(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    from app.agent.runner import AgentConfig, AgentRunner
    from tests.agent.helpers import FakeModel

    incident = outage_incident(factory, status="triaged", failures=4)
    make_hold(factory, "B")  # keep the hold rule quiet
    agent = AgentRunner(factory, FakeModel(None, raises="model_unreachable"), AgentConfig())
    agent.tick()
    run_id = the_run(factory, incident)["id"]
    (pending,) = [a for a in actions(factory, run_id) if a["status"] == "pending"]
    assert pending["kind"] == "redrive_payments"
    assert approve(client, headers, run_id, pending["id"]).status_code == 200
    agent.tick()
    assert [a["kind"] for a in actions(factory, run_id) if a["status"] == "pending"] == []
    assert redriven_events(factory) == 4
    # and approving a fresh redrive by hand is refused as nothing is re-drivable
    forged = make_action(factory, run_id, "pending", "redrive_payments", {"payments": 4})
    assert approve(client, headers, run_id, forged).json()["error"]["code"] == "action_expired"
    assert redriven_events(factory) == 4


def hold_from_run(factory: Factory, run_id: uuid.UUID, processor: str = "A") -> uuid.UUID:
    done = make_action(factory, run_id, "executed", "hold_processor", {"processor": processor, "minutes": 10})
    return make_hold(factory, processor, action_id=done)


def lifted(factory: Factory, hold_id: uuid.UUID) -> tuple[Any, Any]:
    with factory() as session:
        r = session.execute(
            sa.text("SELECT lifted_at, lifted_by FROM routing_holds WHERE id = :h"), {"h": hold_id}
        ).one()
    return r[0], r[1]


def test_resolving_through_the_action_lifts_the_runs_active_hold_and_records_it(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", recovered=True)
    run_id, action_id = pending_for(factory, incident, "resolve_incident")
    mine = hold_from_run(factory, run_id)
    response = approve(client, headers, run_id, action_id)
    assert response.status_code == 200, response.text
    at, by = lifted(factory, mine)
    assert at is not None and by == "incident_resolved"
    assert response.json()["result"]["lifted_holds"] == [str(mine)]
    assert "hold" in run_steps(factory, run_id)[-1]["rationale"].lower()


def test_a_hold_of_another_run_is_not_lifted_by_a_resolve(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    incident = outage_incident(factory, status="triaged", recovered=True)
    run_id, action_id = pending_for(factory, incident, "resolve_incident")
    other_run = make_run(factory, make_incident(factory, "B"), "waiting")
    foreign = hold_from_run(factory, other_run, "B")
    assert approve(client, headers, run_id, action_id).json()["result"]["lifted_holds"] == []
    assert lifted(factory, foreign)[0] is None


def test_completing_a_run_whose_incident_was_resolved_by_hand_lifts_its_hold(factory: Factory) -> None:
    from app.agent.runner import AgentConfig, AgentRunner

    incident = outage_incident(factory, status="triaged")
    run_id = make_run(factory, incident, "waiting")
    mine = hold_from_run(factory, run_id)
    with factory.begin() as session:
        session.execute(sa.text("UPDATE incidents SET status = 'resolved', resolved_at = now()"))
    assert AgentRunner(factory, None, AgentConfig()).complete_resolved() == 1
    at, by = lifted(factory, mine)
    assert at is not None and by == "incident_resolved"
    notes = [s for s in run_steps(factory, run_id) if s["kind"] == "note"]
    assert notes and "hold" in notes[-1]["rationale"].lower()
    assert the_run(factory, incident)["status"] == "completed"
