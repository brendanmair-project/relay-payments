"""An empty or blank RELAY_API_KEY must stop the service from starting (security review 2026-11-21, F1)."""

import pytest
from pydantic import ValidationError

from app.config import Settings


def make(key: str) -> Settings:
    return Settings(relay_api_key=key, database_url="postgresql://x", redis_url="redis://x")


@pytest.mark.parametrize("key", ["", " ", "\t\n"])
def test_empty_or_blank_api_key_is_refused(key):
    with pytest.raises(ValidationError, match="RELAY_API_KEY must not be empty"):
        make(key)


def test_unset_api_key_is_refused(monkeypatch):
    monkeypatch.delenv("RELAY_API_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(database_url="postgresql://x", redis_url="redis://x")


def test_empty_api_key_in_environment_is_refused(monkeypatch):
    monkeypatch.setenv("RELAY_API_KEY", "")
    with pytest.raises(ValidationError, match="RELAY_API_KEY must not be empty"):
        Settings(database_url="postgresql://x", redis_url="redis://x")


def test_non_empty_api_key_is_accepted():
    assert make("a-real-key").relay_api_key == "a-real-key"
