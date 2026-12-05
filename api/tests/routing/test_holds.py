"""REL-71: routing holds (ADR-0019 decision 3): rules, adaptive and hybrid avoid a held processor with reason `held`
while the other is `preferred`; static ignores holds; a hold never applies when the other is not preferred; an expired
or lifted hold stops applying; retries are unchanged."""

from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.routing.holds import active_hold
from app.routing.router import decide_initial, decide_retry
from tests.agent.helpers import make_hold
from tests.routing.conftest import seed

Factory = sessionmaker[Session]
PAYMENT = SimpleNamespace(reference="hold-1", id=None)

pytestmark = pytest.mark.usefixtures("clean_holds")


def decide(factory: Factory) -> tuple[str, str]:
    with factory() as session:
        d = decide_initial(session, PAYMENT)
    return d.processor, d.reason


@pytest.fixture(params=["rules", "adaptive", "hybrid"])
def strategy_name(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("ROUTING_STRATEGY", request.param)
    return str(request.param)


def test_a_held_a_sends_new_payments_to_a_preferred_b(factory: Factory, strategy_name: str) -> None:
    seed(factory, "A", routed=10)
    seed(factory, "B", routed=10)
    make_hold(factory, "A")
    assert decide(factory) == ("B", "held")


def test_a_held_b_sends_new_payments_to_a_preferred_a(factory: Factory, strategy_name: str) -> None:
    seed(factory, "A", routed=10)
    seed(factory, "B", routed=10)
    make_hold(factory, "B")
    assert decide(factory) == ("A", "held")


@pytest.mark.parametrize("b_history", [{}, {"routed": 10, "failed": 10}], ids=["unknown", "avoided"])
def test_a_hold_is_ignored_when_the_other_processor_is_not_preferred(
    factory: Factory, strategy_name: str, b_history: dict[str, int]
) -> None:
    seed(factory, "A", routed=10)
    if b_history:
        seed(factory, "B", **b_history)
    make_hold(factory, "A")
    processor, reason = decide(factory)
    assert reason != "held" and processor == "A"


def test_a_hold_on_a_avoided_a_still_reports_held(factory: Factory) -> None:
    seed(factory, "A", routed=10, failed=10)
    seed(factory, "B", routed=10)
    make_hold(factory, "A")
    assert decide(factory) == ("B", "held")


def test_static_ignores_holds(factory: Factory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ROUTING_STRATEGY", "static")
    seed(factory, "B", routed=10)
    make_hold(factory, "A")
    assert decide(factory) == ("A", "static")


def test_an_ended_or_lifted_hold_stops_applying(factory: Factory, strategy_name: str) -> None:
    seed(factory, "A", routed=10)
    seed(factory, "B", routed=10)
    make_hold(factory, "A", minutes=10, started_minutes_ago=11)  # ended a minute ago, not yet closed by the agent
    make_hold(factory, "A", lifted=True)
    with factory() as session:
        assert active_hold(session) is None
    assert decide(factory)[1] != "held"


def test_active_hold_names_the_held_processor(factory: Factory) -> None:
    with factory() as session:
        assert active_hold(session) is None
    make_hold(factory, "B")
    with factory() as session:
        assert active_hold(session) == "B"


def test_the_decision_snapshot_names_the_hold_and_keeps_the_health(factory: Factory) -> None:
    seed(factory, "A", routed=10)
    seed(factory, "B", routed=10)
    make_hold(factory, "A")
    with factory() as session:
        data = decide_initial(session, PAYMENT).data or {}
    assert data["hold"] == {"processor": "A"}
    assert data["health"]["B"]["state"] == "preferred"


def test_retries_are_unchanged_by_a_hold(factory: Factory) -> None:
    make_hold(factory, "B")
    d = decide_retry("A")
    assert (d.processor, d.reason) == ("B", "retry")
