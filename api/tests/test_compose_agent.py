"""REL-70 (PR-33): the compose file runs the operations agent as its own default-stack service."""

import re
from pathlib import Path

import pytest

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


@pytest.fixture
def text() -> str:
    if not COMPOSE.exists():
        pytest.skip("docker-compose.yml is not part of the api image")
    return COMPOSE.read_text(encoding="utf-8")


def service(text: str, name: str) -> str:
    match = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", text, re.S | re.M)
    assert match, f"service {name} missing"
    return match.group(1)


def test_agent_is_its_own_container_from_the_api_image(text: str) -> None:
    block = service(text, "agent")
    assert "<<: *api-image" in block
    assert '["python", "-m", "app.agent"]' in block
    assert re.search(r"^    restart: unless-stopped$", block, re.M)
    assert re.search(r"^    stop_grace_period: \d+s$", block, re.M)
    assert "agent-heartbeat" in block and re.search(r"^    healthcheck:$", block, re.M)


def test_agent_waits_for_migrate_and_postgres_and_has_no_port_or_profile(text: str) -> None:
    block = service(text, "agent")
    assert re.search(r"^      migrate:\n        condition: service_completed_successfully$", block, re.M)
    assert re.search(r"^      postgres:\n        condition: service_healthy$", block, re.M)
    assert not re.search(r"^    ports:|^    profiles:", block, re.M)


def test_agent_does_not_receive_the_api_key(text: str) -> None:
    assert "RELAY_API_KEY" not in service(text, "agent")


def test_no_payment_processing_service_runs_the_agent(text: str) -> None:
    for name in ("worker", "explainer", "publisher", "api", "incidents"):
        assert "app.agent" not in service(text, name), name
