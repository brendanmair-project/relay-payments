"""REL-69 (api-contract.md): `GET /agent/runs` and `GET /agent/runs/{id}` on real incident rows."""

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.agent.store import append_step
from tests.agent.helpers import NOW, Factory, make_action, make_incident, make_run


@pytest.fixture
def headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


def steps(factory: Factory, run_id: uuid.UUID, count: int) -> None:
    for i in range(count):
        with factory.begin() as session:
            append_step(session, run_id, 1, "note", rationale=f"step {i + 1}")


def test_both_endpoints_require_the_key(client: TestClient) -> None:
    for path in ("/agent/runs", f"/agent/runs/{uuid.uuid4()}"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-API-Key": "wrong"}).status_code == 401


def test_an_empty_list(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/agent/runs", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"items": []}


def test_list_is_newest_first_with_counts_and_is_final(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    older = make_run(factory, make_incident(factory, "A"), "completed", NOW - timedelta(hours=2))
    newer = make_run(factory, make_incident(factory, "B"), "waiting", NOW)
    steps(factory, newer, 3)
    make_action(factory, newer, "pending")
    make_action(factory, newer, "executed", "resolve_incident")
    items = client.get("/agent/runs", headers=headers).json()["items"]
    assert [i["id"] for i in items] == [str(newer), str(older)]
    first, second = items
    assert (first["status"], first["is_final"], first["step_count"], first["pending_action_count"]) == (
        "waiting",
        False,
        3,
        1,
    )
    assert (second["status"], second["is_final"], second["step_count"], second["pending_action_count"]) == (
        "completed",
        True,
        0,
        0,
    )
    assert second["finished_at"] is not None and first["finished_at"] is None
    assert {"incident_id", "attempt", "severity", "cause", "confidence", "started_at", "lease_expires_at"} <= set(first)


@pytest.mark.parametrize(
    "status,final", [("running", False), ("waiting", False), ("completed", True), ("failed", True)]
)
def test_is_final_follows_the_status(
    client: TestClient, headers: dict[str, str], factory: Factory, status: str, final: bool
) -> None:
    make_run(factory, make_incident(factory), status)
    item = client.get("/agent/runs", headers=headers).json()["items"][0]
    assert (item["status"], item["is_final"]) == (status, final)


def test_executed_failed_rejected_and_expired_actions_are_not_counted_as_pending(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    run_id = make_run(factory, make_incident(factory))
    for status in ("executed", "failed", "rejected", "expired"):
        make_action(factory, run_id, status)
    assert client.get("/agent/runs", headers=headers).json()["items"][0]["pending_action_count"] == 0


def test_filters(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    inc_a = make_incident(factory, "A")
    run_a = make_run(factory, inc_a, "running")
    make_run(factory, make_incident(factory, "B"), "completed")
    by_incident = client.get("/agent/runs", params={"incident_id": str(inc_a)}, headers=headers).json()["items"]
    assert [i["id"] for i in by_incident] == [str(run_a)]
    by_status = client.get("/agent/runs", params={"status": "completed"}, headers=headers).json()["items"]
    assert [i["status"] for i in by_status] == ["completed"]
    both = client.get("/agent/runs", params={"incident_id": str(inc_a), "status": "completed"}, headers=headers)
    assert both.json() == {"items": []}
    unknown = client.get("/agent/runs", params={"incident_id": str(uuid.uuid4())}, headers=headers)
    assert unknown.status_code == 200 and unknown.json() == {"items": []}


@pytest.mark.parametrize("params", [{"status": "paused"}, {"status": "pending"}, {"incident_id": "not-a-uuid"}])
def test_invalid_filters_answer_422(client: TestClient, headers: dict[str, str], params: dict[str, str]) -> None:
    response = client.get("/agent/runs", params=params, headers=headers)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_list_returns_at_most_100(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    for i in range(101):
        make_run(factory, make_incident(factory), "completed", NOW - timedelta(minutes=i))
    assert len(client.get("/agent/runs", headers=headers).json()["items"]) == 100


def test_detail_returns_steps_in_order_and_all_actions(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    run_id = make_run(factory, make_incident(factory), "waiting")
    steps(factory, run_id, 4)
    pending = make_action(factory, run_id, "pending")
    done = make_action(factory, run_id, "rejected", "resolve_incident")
    body = client.get(f"/agent/runs/{run_id}", headers=headers).json()
    assert body["id"] == str(run_id) and body["is_final"] is False
    assert [s["seq"] for s in body["steps"]] == [1, 2, 3, 4]
    assert [s["rationale"] for s in body["steps"]] == [f"step {i}" for i in range(1, 5)]
    assert {
        "attempt",
        "kind",
        "inputs",
        "output",
        "source",
        "model",
        "fallback_reason",
        "confidence",
        "duration_ms",
    } <= set(body["steps"][0])
    by_id = {a["id"]: a for a in body["actions"]}
    assert set(by_id) == {str(pending), str(done)}
    assert by_id[str(pending)]["is_final"] is False and by_id[str(done)]["is_final"] is True
    assert {"kind", "params", "status", "rationale", "confidence", "proposed_at", "expires_at", "result"} <= set(
        by_id[str(done)]
    )


def test_after_seq_returns_only_newer_steps(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    steps(factory, run_id, 5)
    url = f"/agent/runs/{run_id}"
    assert [s["seq"] for s in client.get(url, params={"after_seq": 3}, headers=headers).json()["steps"]] == [4, 5]
    assert client.get(url, params={"after_seq": 5}, headers=headers).json()["steps"] == []
    assert len(client.get(url, params={"after_seq": 0}, headers=headers).json()["steps"]) == 5


def test_unknown_run_is_404(client: TestClient, headers: dict[str, str]) -> None:
    for raw in (str(uuid.uuid4()), "not-a-uuid"):
        response = client.get(f"/agent/runs/{raw}", headers=headers)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_negative_after_seq_is_422(client: TestClient, headers: dict[str, str], factory: Factory) -> None:
    run_id = make_run(factory, make_incident(factory))
    for value in ("-1", "x"):
        response = client.get(f"/agent/runs/{run_id}", params={"after_seq": value}, headers=headers)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_failed"
