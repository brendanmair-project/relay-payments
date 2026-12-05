"""REL-75: the pure parts of `scripts/record_replay.py` (URL keys, change-only series, the versioned document).

The exporter is a host script (standard library only), so the test loads it by path and skips inside the api image,
where the repository's scripts folder is not present.
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "record_replay.py"

pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="the repository scripts are not in this image")


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("record_replay_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name
    spec.loader.exec_module(module)
    return module


def test_url_key_drops_volatile_parameters_and_sorts_the_rest() -> None:
    rr = load()
    assert rr.url_key("/api/analytics?from=2026-01-01T00:00:00Z&to=2026-01-02T00:00:00Z") == "/api/analytics"
    assert rr.url_key("/api/agent/runs/abc?after_seq=4") == "/api/agent/runs/abc"
    assert rr.url_key("/api/payments?limit=20") == "/api/payments?limit=20"
    assert rr.url_key("/api/x?b=2&a=1&to=3") == "/api/x?a=1&b=2"


def test_a_series_keeps_only_the_changes() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/a", 0, 200, '{"x": 1}')
    rec.observe("/api/a", 1000, 200, '{"x":1}')  # same body, different spacing: not a change
    rec.observe("/api/a", 2000, 200, '{"x":2}')
    rec.observe("/api/a", 3000, 404, '{"error":{"code":"not_found"}}')
    rec.observe("/api/a", 4000, 404, '{"error":{"code":"not_found"}}')
    assert rec.series["/api/a"] == [
        {"t_ms": 0, "status": 200, "body": {"x": 1}},
        {"t_ms": 2000, "status": 200, "body": {"x": 2}},
        {"t_ms": 3000, "status": 404, "body": {"error": {"code": "not_found"}}},
    ]


def test_a_body_that_is_not_json_is_kept_as_text() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/a", 0, 503, "upstream down")
    assert rec.series["/api/a"][0]["body"] == "upstream down"


def test_ids_are_found_in_the_lists_that_were_recorded() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/payments?limit=20", 0, 200, json.dumps({"items": [{"id": "p1"}, {"id": "p2"}]}))
    rec.observe("/api/payments?limit=20", 1000, 200, json.dumps({"items": [{"id": "p3"}, {"id": "p2"}]}))
    rec.observe("/api/incidents?limit=20", 0, 200, json.dumps({"items": [{"id": "i1"}]}))
    rec.observe("/api/agent/runs", 0, 200, json.dumps({"items": [{"id": "r1"}]}))
    rec.observe("/api/agent/runs/r1", 0, 200, json.dumps({"id": "r1", "actions": [{"id": "a1", "status": "pending"}]}))
    ids = rec.ids()
    assert ids.payments == ["p1", "p2", "p3"]
    assert ids.incidents == ["i1"]
    assert ids.runs == ["r1"]
    assert rec.pending_actions() == [("r1", "a1")]


def test_a_decided_action_is_no_longer_pending() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/agent/runs/r1", 0, 200, json.dumps({"id": "r1", "actions": [{"id": "a1", "status": "pending"}]}))
    rec.observe("/api/agent/runs/r1", 5000, 200, json.dumps({"id": "r1", "actions": [{"id": "a1", "status": "done"}]}))
    assert rec.pending_actions() == []


def test_the_document_is_versioned_synthetic_and_labelled() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/demo/run", 0, 200, '{"state":"idle"}')
    doc = rr.build_document(
        rec,
        seed=7,
        rate=2.0,
        path="rules",
        recorded_at="2026-11-17T10:00:00Z",
        duration_ms=1234,
        actions={"POST /api/demo/run": {"status": 202, "body": {"state": "running"}}},
        approval_delay_ms=5000,
    )
    assert doc["format"] == "relay-replay/1"
    assert doc["synthetic"] is True
    assert doc["seed"] == 7 and doc["rate"] == 2.0 and doc["path"] == "rules"
    assert doc["duration_ms"] == 1234
    assert doc["approvals"] == {"scripted": True, "delay_ms": 5000}
    assert doc["actions"]["POST /api/demo/run"]["status"] == 202
    assert doc["series"]["/api/demo/run"][0]["body"] == {"state": "idle"}


def test_the_document_refuses_a_path_other_than_rules_or_model() -> None:
    rr = load()
    with pytest.raises(ValueError):
        rr.build_document(
            rr.Recording(),
            seed=1,
            rate=1.0,
            path="cloud",
            recorded_at="x",
            duration_ms=0,
            actions={},
            approval_delay_ms=0,
        )


@pytest.mark.parametrize(
    "leak",
    [
        "x-api-key: abc",
        "http://api:8000/payments",
        "http://127.0.0.1:8000",
        "host.docker.internal",
        "someone@example.com",
        "call +1 415 555 0100",
    ],
)
def test_the_check_refuses_a_document_that_leaks(leak: str) -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe("/api/a", 0, 200, json.dumps({"text": leak}))
    doc = rr.build_document(
        rec, seed=1, rate=1.0, path="rules", recorded_at="x", duration_ms=0, actions={}, approval_delay_ms=0
    )
    with pytest.raises(ValueError):
        rr.check_document(doc)


def test_the_check_accepts_a_clean_document() -> None:
    rr = load()
    rec = rr.Recording()
    rec.observe(
        "/api/payments?limit=20", 0, 200, json.dumps({"items": [{"id": "0b3c1f5e-1111-4222-8333-444455556666"}]})
    )
    doc = rr.build_document(
        rec,
        seed=1,
        rate=1.0,
        path="rules",
        recorded_at="2026-11-17T10:00:00Z",
        duration_ms=0,
        actions={},
        approval_delay_ms=0,
    )
    rr.check_document(doc)
