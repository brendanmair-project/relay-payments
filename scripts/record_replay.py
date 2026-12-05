"""Record one seeded story run as the static replay's data (REL-75).

Run from the repository root with Docker (nothing else is needed for the rules path):

    python scripts/record_replay.py                 # rules path: the model is unreachable, every answer is rules text
    python scripts/record_replay.py --model         # model path, only when the host Ollama runs (recorded as such)
    python scripts/record_replay.py --out frontend/replay/story.json

Standard library only, like the other host scripts. It records what the browser saw: it brings up a clean stack
(`docker compose down -v`, `up -d --wait --build`), starts the story through the console's own endpoint
(`POST /api/demo/run` on the frontend, the same route the "Run the outage demo" button uses), and polls every GET
route the console uses about once a second until the story has finished and the agent's run is final. Each pending
agent action is approved through the console's own approve route after a fixed delay (5 s) so the "waiting for your
approval" caption lasts long enough to be seen; the file says the approvals were scripted. Per route (path plus
query, see `url_key`) only the changes are kept: `[{t_ms, status, body}]`.

The file is `format: "relay-replay/1"`, `synthetic: true`. Before writing, `check_document` refuses a leak (the key
header, internal host names, e-mail addresses, phone-like numbers) and the file must stay under 2 MiB. The stack is
stopped at the end (`docker compose down -v`) unless --keep is given. All data is synthetic.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent.parent
FORMAT = "relay-replay/1"
DEFAULT_OUT = ROOT / "frontend" / "replay" / "story.json"
SIZE_LIMIT = 2 * 1024 * 1024  # the per-file cap of the static host
APPROVAL_DELAY_MS = 5000
POLL_SECONDS = 1.0
UNREACHABLE_MODEL = "http://127.0.0.1:9"
DEFAULT_OLLAMA_URL = "http://host.docker.internal:11434"
STORY_SEED = 66  # the simulator's STORY_SEED and STORY_RATE defaults (simulator/app/story.py)
STORY_RATE = 4.0
# Query parameters the console builds from the clock or from what it already holds; they are not part of a route's key.
VOLATILE = frozenset({"from", "to", "after_seq"})
PATHS = ("rules", "model")

# What the recording must never hold (PR-27). The same patterns guard the static build in the frontend tests.
LEAKS: list[tuple[str, re.Pattern[str]]] = [
    ("API key header", re.compile(r"x-api-key", re.I)),
    (
        "internal host name",
        re.compile(
            r"\b(?:api|simulator):|\b(?:postgres|valkey|ollama)\b|localhost|127\.0\.0\.1|host\.docker\.internal", re.I
        ),
    ),
    ("e-mail address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone-like number", re.compile(r"(?<![\w-])\+?\d{1,3}[ .-]?\(?\d{2,4}\)?[ .-]\d{3,4}[ .-]\d{3,4}(?![\w-])")),
]


def url_key(url: str) -> str:
    """A route's key: the path plus its query without the volatile parameters, the rest sorted by name."""
    parts = urlsplit(url)
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in VOLATILE)
    return parts.path + ("?" + urlencode(query) if query else "")


def _parse(body: str) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return body


@dataclass
class Ids:
    payments: list[str]
    incidents: list[str]
    runs: list[str]


class Recording:
    """Per route key, the list of changes in order. A change is a different status or a different parsed body."""

    def __init__(self) -> None:
        self.series: dict[str, list[dict[str, Any]]] = {}

    def observe(self, key: str, t_ms: int, status: int, body: str) -> bool:
        parsed = _parse(body)
        records = self.series.setdefault(key, [])
        if records and records[-1]["status"] == status and records[-1]["body"] == parsed:
            return False
        records.append({"t_ms": t_ms, "status": status, "body": parsed})
        return True

    def latest(self, key: str) -> Any:
        records = self.series.get(key)
        return records[-1]["body"] if records else None

    def _list_ids(self, key: str) -> list[str]:
        """Every id that appeared in the list route over the whole recording, in order of first appearance."""
        seen: list[str] = []
        for record in self.series.get(key, []):
            body = record["body"]
            for item in body.get("items", []) if isinstance(body, dict) else []:
                if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] not in seen:
                    seen.append(item["id"])
        return seen

    def ids(self) -> Ids:
        return Ids(
            payments=self._list_ids("/api/payments?limit=20"),
            incidents=self._list_ids("/api/incidents?limit=20"),
            runs=self._list_ids("/api/agent/runs"),
        )

    def pending_actions(self) -> list[tuple[str, str]]:
        """(run id, action id) for each action whose latest recorded state is pending."""
        pending: list[tuple[str, str]] = []
        for key in self.series:
            if not key.startswith("/api/agent/runs/"):
                continue
            body = self.latest(key)
            if not isinstance(body, dict):
                continue
            for action in body.get("actions", []):
                if isinstance(action, dict) and action.get("status") == "pending":
                    pending.append((str(body.get("id")), str(action.get("id"))))
        return pending


def build_document(
    rec: Recording,
    *,
    seed: int,
    rate: float,
    path: str,
    recorded_at: str,
    duration_ms: int,
    actions: dict[str, Any],
    approval_delay_ms: int,
) -> dict[str, Any]:
    if path not in PATHS:
        raise ValueError(f"path must be one of {PATHS}, not {path!r}")
    return {
        "format": FORMAT,
        "synthetic": True,
        "seed": seed,
        "rate": rate,
        "path": path,
        "recorded_at": recorded_at,
        "duration_ms": duration_ms,
        "approvals": {"scripted": True, "delay_ms": approval_delay_ms},
        "actions": actions,
        "series": rec.series,
    }


def check_document(doc: dict[str, Any]) -> None:
    """Refuse a document that holds a key header, an internal host name, an e-mail address or a phone-like number."""
    text = json.dumps(doc, ensure_ascii=False)
    for label, pattern in LEAKS:
        found = pattern.search(text)
        if found:
            raise ValueError(f"the recording holds a {label}: {found.group(0)!r}")


# ---- Live part: Docker and the console on the host ----


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def compose(args: list[str], env: dict[str, str]) -> None:
    result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
        ["docker", "compose", *args],  # noqa: S607 - docker from PATH is intended
        cwd=ROOT,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",  # compose prints progress glyphs a Windows code page cannot decode
        check=False,
    )
    if result.returncode != 0:
        sys.exit(f"FAIL docker compose {' '.join(args)} exited {result.returncode}: {(result.stderr or '')[-1200:]}")


def call(base: str, method: str, path: str, body: dict | None = None, timeout: float = 20) -> tuple[int, str]:
    """One request to the console exactly as the browser makes it (same origin, no key: the server route adds it)."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Origin": base, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    # Connect to 127.0.0.1 (a name lookup of "localhost" can try ::1 first and wait) but present the console's own
    # origin and host, which its same-origin check compares.
    headers["Host"] = urlsplit(base).netloc
    target = base.replace("//localhost", "//127.0.0.1", 1) + path
    request = urllib.request.Request(target, data=data, method=method, headers=headers)  # noqa: S310 - local
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except OSError as error:
        return 0, str(error)


def fixed_routes() -> list[str]:
    """Every GET the home page makes (the analytics window is the console's own: the last 24 hours)."""
    now = datetime.now(UTC)
    window = urlencode({"from": (now - timedelta(hours=24)).isoformat(), "to": now.isoformat()})
    return [
        "/api/demo/state",
        "/api/demo/run",
        "/api/processors/health",
        "/api/payments?limit=20",
        "/api/incidents?limit=20",
        "/api/routing/holds",
        "/api/agent/runs",
        f"/api/analytics?{window}",
        "/api/analytics/baseline",
    ]


def routes_for(rec: Recording) -> list[str]:
    ids = rec.ids()
    routes = fixed_routes()
    routes += [f"/api/agent/runs/{r}" for r in ids.runs]
    for incident in ids.incidents:
        routes += [
            f"/api/incidents/{incident}",
            f"/api/incidents/{incident}/summary",
            f"/api/agent/runs?incident_id={incident}",
        ]
    for payment in ids.payments:
        routes += [f"/api/payments/{payment}", f"/api/payments/{payment}/explanation"]
    return routes


def story_finished(rec: Recording) -> bool:
    run = rec.latest("/api/demo/run")
    return isinstance(run, dict) and run.get("state") in ("finished", "stopped", "failed")


def agent_settled(rec: Recording) -> bool:
    runs = rec.latest("/api/agent/runs")
    items = runs.get("items", []) if isinstance(runs, dict) else []
    return bool(items) and all(item.get("is_final") for item in items) and not rec.pending_actions()


def record(base: str, timeout_s: float, delay_ms: int) -> tuple[Recording, dict[str, Any], int]:
    rec = Recording()
    pool = ThreadPoolExecutor(max_workers=16)

    def poll(t_ms: int) -> None:
        routes = routes_for(rec)
        for route, (status, body) in zip(routes, pool.map(lambda r: call(base, "GET", r), routes), strict=True):
            rec.observe(url_key(route), t_ms, status, body)

    poll(0)  # the console before anything runs
    started = time.monotonic()
    status, body = call(base, "POST", "/api/demo/run")
    if status not in (200, 201, 202):
        sys.exit(f"FAIL POST /api/demo/run returned {status}: {body[:200]}")
    actions = {"POST /api/demo/run": {"status": status, "body": _parse(body)}}
    rec.observe("/api/demo/run", 1, status, body)  # 1 ms in: the run's first state, as the button's response shows it
    first_seen: dict[tuple[str, str], int] = {}
    approved: set[tuple[str, str]] = set()
    settled_at: int | None = None
    while True:
        t_ms = int((time.monotonic() - started) * 1000)
        if t_ms > timeout_s * 1000:
            sys.exit(f"FAIL the story and the agent did not settle within {timeout_s:.0f} s")
        cycle = time.monotonic()
        poll(t_ms)
        for pair in rec.pending_actions():
            first_seen.setdefault(pair, t_ms)
            if pair not in approved and t_ms - first_seen[pair] >= delay_ms:
                code, answer = call(base, "POST", f"/api/agent/runs/{pair[0]}/actions/{pair[1]}/approve")
                approved.add(pair)
                log(f"approved action {pair[1][:8]} (scripted, {t_ms - first_seen[pair]} ms after it appeared): {code}")
                if code != 200:
                    log(f"WARNING approve answered {code}: {answer[:120]}")
        if story_finished(rec) and agent_settled(rec):
            settled_at = settled_at or t_ms
            if t_ms - settled_at >= 2 * POLL_SECONDS * 1000:  # two more polls so the last changes are caught
                return rec, actions, t_ms
        else:
            settled_at = None
        time.sleep(max(0.0, POLL_SECONDS - (time.monotonic() - cycle)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", action="store_true", help="use the host Ollama model path (recorded as such)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="where to write the recording")
    parser.add_argument("--base", default="http://localhost:3000", help="the console's address on the host")
    parser.add_argument("--timeout", type=float, default=900, help="seconds to wait for the story and the agent")
    parser.add_argument("--approval-delay-ms", type=int, default=APPROVAL_DELAY_MS)
    parser.add_argument("--keep", action="store_true", help="leave the stack running afterwards")
    args = parser.parse_args(argv)
    # The stack's key is a throwaway value made here (compose needs one); it never reaches the recording.
    env = {
        "RELAY_API_KEY": os.environ.get("RELAY_API_KEY") or secrets.token_urlsafe(24),
        "OLLAMA_URL": DEFAULT_OLLAMA_URL if args.model else UNREACHABLE_MODEL,
    }
    path = "model" if args.model else "rules"
    log(f"recording the {path} path: fresh stack")
    compose(["down", "-v"], env)
    try:
        compose(["up", "-d", "--wait", "--build"], env)
        log("stack is up; starting the story")
        rec, actions, duration_ms = record(args.base, args.timeout, args.approval_delay_ms)
    finally:
        if not args.keep:
            compose(["down", "-v"], env)
    doc = build_document(
        rec,
        seed=STORY_SEED,
        rate=STORY_RATE,
        path=path,
        recorded_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        duration_ms=duration_ms,
        actions=actions,
        approval_delay_ms=args.approval_delay_ms,
    )
    check_document(doc)
    text = json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    size = len(text.encode("utf-8"))
    if size > SIZE_LIMIT:
        sys.exit(f"FAIL the recording is {size} bytes; the cap is {SIZE_LIMIT}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", newline="\n")
    log(f"wrote {out} ({size} bytes, {duration_ms / 1000:.0f} s, {len(rec.series)} routes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
