"""REL-71: `GET /routing/holds` and `POST /routing/holds/{id}/lift`."""

import uuid

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from tests.agent.helpers import Factory, make_action, make_hold, make_incident, make_run, row, run_steps

pytestmark = pytest.mark.usefixtures("clean_holds")


@pytest.fixture
def headers(api_key: str) -> dict[str, str]:
    return {"X-API-Key": api_key}


def test_the_list_has_active_holds_and_the_last_twenty_ended(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    assert client.get("/routing/holds", headers=headers).json() == {"active": [], "ended": []}
    for i in range(22):
        make_hold(factory, "B", minutes=5, started_minutes_ago=10 + i, lifted=True)
    active = make_hold(factory, "A")
    body = client.get("/routing/holds", headers=headers).json()
    assert [h["id"] for h in body["active"]] == [str(active)]
    assert body["active"][0]["is_active"] is True and body["active"][0]["processor"] == "A"
    assert len(body["ended"]) == 20 and all(h["is_active"] is False for h in body["ended"])
    assert body["ended"][0]["lifted_by"] == "console"  # the most recently ended comes first


def test_lifting_ends_the_hold_and_records_who_and_when(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    hold = make_hold(factory, "A")
    response = client.post(f"/routing/holds/{hold}/lift", headers=headers, json={"lifted_by": "alice"})
    assert response.status_code == 200, response.text
    assert (response.json()["lifted_by"], response.json()["is_active"]) == ("alice", False)
    assert response.json()["lifted_at"] is not None
    assert row(factory, "SELECT lifted_by FROM routing_holds") == "alice"


def test_lifting_defaults_to_the_console_and_writes_a_note_on_the_run(
    client: TestClient, headers: dict[str, str], factory: Factory
) -> None:
    run_id = make_run(factory, make_incident(factory, "A"), "waiting")
    action_id = make_action(factory, run_id, "executed", "hold_processor", {"processor": "A", "minutes": 10})
    hold = make_hold(factory, "A", action_id=action_id)
    assert client.post(f"/routing/holds/{hold}/lift", headers=headers).json()["lifted_by"] == "console"
    (step,) = run_steps(factory, run_id)
    assert step["kind"] == "note" and "lifted" in step["rationale"]


def test_lifting_an_unknown_hold_is_404(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post(f"/routing/holds/{uuid.uuid4()}/lift", headers=headers).status_code == 404
    assert client.post("/routing/holds/not-a-uuid/lift", headers=headers).status_code == 404


@pytest.mark.parametrize("kind", ["lifted", "ended"])
def test_lifting_a_hold_that_is_not_active_is_409(
    client: TestClient, headers: dict[str, str], factory: Factory, kind: str
) -> None:
    hold = (
        make_hold(factory, "A", lifted=True)
        if kind == "lifted"
        else make_hold(factory, "A", minutes=5, started_minutes_ago=6)
    )
    response = client.post(f"/routing/holds/{hold}/lift", headers=headers)
    assert response.status_code == 409 and response.json()["error"]["code"] == "hold_not_active"


def test_a_lifted_hold_lets_a_new_one_start(factory: Factory) -> None:
    first = make_hold(factory, "A")
    with factory.begin() as session:
        session.execute(
            sa.text("UPDATE routing_holds SET lifted_at = now(), lifted_by = 'x' WHERE id = :i"), {"i": first}
        )
    make_hold(factory, "B")
    assert row(factory, "SELECT count(*) FROM routing_holds WHERE lifted_at IS NULL") == 1
