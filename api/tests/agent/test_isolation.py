"""REL-70 / PR-33: the agent never runs inside payment processing, and a hung model cannot delay it."""

import ast
import re
import threading
import time
from pathlib import Path

import pytest

from app.agent.runner import AgentConfig, AgentRunner
from app.core.correlation import bind_correlation_id
from app.domain.lifecycle import Event, PaymentState
from app.services.transitions import apply_transition, create_payment
from tests.agent.helpers import Factory, FakeModel, outage_incident

APP = Path(__file__).resolve().parents[2] / "app"
AGENT_FILES = [APP / "agent" / f"{name}.py" for name in ("runner", "__main__", "facts", "classify", "recommend")]


def imports_of(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


@pytest.mark.parametrize("package", ["worker", "explainer", "explain", "outbox", "routing"])
def test_payment_processing_modules_never_import_the_agent(package: str) -> None:
    files = list((APP / package).rglob("*.py"))
    assert files
    for path in files:
        assert not [n for n in imports_of(path) if n == "app.agent" or n.startswith("app.agent.")], path


def test_the_agent_modules_never_read_the_api_key() -> None:
    assert AGENT_FILES
    for path in AGENT_FILES:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"RELAY_API_KEY|relay_api_key|get_settings", text), path.name


def test_a_hung_model_does_not_delay_payment_processing(factory: Factory) -> None:
    outage_incident(factory)
    started, release = threading.Event(), threading.Event()

    def hang() -> None:
        started.set()
        release.wait(timeout=30)

    agent = AgentRunner(
        factory, FakeModel({"cause": "outage", "severity": "SEV2", "reasoning": "x"}, on_call=hang), AgentConfig()
    )
    thread = threading.Thread(target=agent.tick)
    thread.start()
    try:
        assert started.wait(timeout=30), "the agent never reached the model call"
        began = time.monotonic()
        with bind_correlation_id("corr-isolation"), factory.begin() as session:  # a payment moves while the model hangs
            pid = create_payment(session, amount_minor=500, currency="USD", description=None)
            apply_transition(
                session,
                pid,
                Event.ROUTE,
                expected_status=PaymentState.RECEIVED,
                expected_attempt=0,
                retries_enabled=False,
                processor="B",
                reason="initial",
            )
        assert time.monotonic() - began < 2
    finally:
        release.set()
        thread.join(timeout=30)
    assert not thread.is_alive()
