"""Run the agent evaluation: seeded scenarios, a fresh stack each, an analyst that approves, recorded as JSON (REL-74).

Run from the repository root with Docker, a host Ollama with the model pulled, and RELAY_API_KEY in the environment
(any local value; the stack is rebuilt from nothing each run). Setup, once:

    ollama pull granite3.3:2b
    python -m venv eval/.venv && eval/.venv/Scripts/pip install -r eval/requirements.txt   # the scorer (Windows path)

Then the one documented command (resumes; a run already recorded is skipped, so it can be split into parts):

    python scripts/agent_eval.py --max-minutes 100

    python scripts/agent_eval.py --dry-run          # list what is left to run
    python scripts/agent_eval.py --only quiet       # one scenario
    python scripts/agent_eval.py --trial --build    # REL-77: the analyst only lifts the hold, never rejects one

Standard library only, like the other scripts (it imports the load generator from `simulator/`, also standard library).
For each run in the plan (scenario by scenario: 3 model repeats, then 1 rules-only run; `eval/scenarios.json`):

1. `docker compose down -v`, then `up -d --wait`; the model path uses the host Ollama (`OLLAMA_URL`), the rules path
   `OLLAMA_URL=http://127.0.0.1:9`, so the model is unreachable and every answer comes from the rules;
2. run the scenario with the load generator on a thread (public API and control API only);
3. act as the analyst on the main thread: approve each pending recommendation (as the console would) until every
   incident's run is final, a run stops changing, or the time limit passes; once the fault has ended, lift any active
   hold and reject any further hold proposal (a person releases a hold when the outage is over; it would otherwise
   keep the recovered processor from receiving the traffic that records its recovery);
4. record the incidents, the agent runs with their steps and actions, and the analyst's events under
   `docs/evaluation/agent-eval/runs/<scenario>__<path>__<repeat>.json` (no payment descriptions; small files).

`--max-minutes` stops starting new runs when another run might pass the limit (a background command is cut at two
hours), so run it again to continue. Exits 0 when every planned run is recorded, 3 when runs remain. All data is
synthetic. The stack is left running after the last run; stop it with `docker compose down -v`.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "simulator"))

from generator.client import RelayClient, urllib_transport  # noqa: E402
from generator.runner import DEFAULT_DRAIN_TIMEOUT_SECONDS, run_scenario  # noqa: E402
from generator.scenarios import SCENARIOS, ControlStep, ProfileStep  # noqa: E402

LABELS_FILE = ROOT / "eval" / "scenarios.json"
OUT_DIR = ROOT / "docs" / "evaluation" / "agent-eval" / "runs"
TRIAL_DIR = ROOT / "docs" / "evaluation" / "agent-eval" / "trial"
TRIAL_SPEC = ("outage-story", "model", 1)
TRIAL_NAME = "lift-after-fix"
RECORD_FORMAT = 1
UNREACHABLE_MODEL = "http://127.0.0.1:9"
DEFAULT_OLLAMA_URL = "http://host.docker.internal:11434"
MODEL_NAME = "granite3.3:2b"
TEXT_LIMIT = 300
HOLD_OVER_REASON = "The outage is over, so a hold is not needed."
PER_RUN_MINUTES = 10  # the longest run seen is well under this; the part budget keeps a margin of one run
DRAIN_TIMEOUT_SECONDS = 3 * DEFAULT_DRAIN_TIMEOUT_SECONDS  # both processors can be down: payments retry for longer


@dataclass(frozen=True)
class RunSpec:
    scenario: str
    path: str  # model or rules
    repeat: int


def load_labels() -> dict[str, Any]:
    return json.loads(LABELS_FILE.read_text(encoding="utf-8"))


def plan_runs(labels: dict[str, Any]) -> list[RunSpec]:
    """Scenario by scenario: the model repeats, then the rules-only baseline repeats."""
    plan = []
    for scenario in labels["scenarios"]:
        plan += [RunSpec(scenario, "model", n) for n in range(1, labels["model_repeats"] + 1)]
        plan += [RunSpec(scenario, "rules", n) for n in range(1, labels["rules_repeats"] + 1)]
    return plan


def run_name(spec: RunSpec) -> str:
    return f"{spec.scenario}__{spec.path}__{spec.repeat}"


def recorded_names(out_dir: Path) -> set[str]:
    """Names of runs with a complete, readable record (a half-written file is redone)."""
    names = set()
    for file in Path(out_dir).glob("*.json"):
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("format") == RECORD_FORMAT:
            names.add(file.stem)
    return names


def remaining(plan: list[RunSpec], out_dir: Path) -> list[RunSpec]:
    done = recorded_names(out_dir)
    return [spec for spec in plan if run_name(spec) not in done]


def write_record(out_dir: Path, spec: RunSpec, record: dict[str, Any], name: str | None = None) -> Path:
    """Sorted keys, LF line endings, replaced whole (write a temporary file, then rename)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"{name or run_name(spec)}.json"
    temp = out_dir / f"{name or run_name(spec)}.json.tmp"
    with temp.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, indent=1, sort_keys=True) + "\n")
    temp.replace(final)
    return final


def trial_record(record: dict[str, Any]) -> dict[str, Any]:
    """The trial summary of one recorded run: the actions and the analyst's events, steps left out (as in REL-74).

    `hold_proposals_after_lift` counts the `hold_processor` actions proposed after the analyst's first lift.
    """
    runs = record["agent_runs"]
    actions = [a for r in runs for a in r["actions"]]
    kinds: dict[str, int] = {}
    for a in actions:
        kinds[a["kind"]] = kinds.get(a["kind"], 0) + 1
    lifts = [e["at"] for e in record["analyst"]["events"] if e["event"] == "lift_hold" and e.get("at")]
    first_lift = min(lifts) if lifts else None
    after = [a for a in actions if a["kind"] == "hold_processor" and first_lift and a["proposed_at"] > first_lift]
    return {
        "format": RECORD_FORMAT,
        "synthetic": True,
        "note": (
            "Trial for REL-77, not part of the 20 recorded runs: the analyst approved every proposal and lifted the "
            "hold once the outage was over, and never rejected a later hold (the REL-74 trial analyst). Steps are "
            "left out; actions and analyst events are kept."
        ),
        "scenario": record["scenario"],
        "path": record["path"],
        "seed": record["seed"],
        "rate": record["rate"],
        "incidents": record["incidents"],
        "run": [{k: r[k] for k in ("status", "severity", "cause", "started_at", "finished_at")} for r in runs],
        "step_count": sum(len(r["steps"]) for r in runs),
        "action_kinds": dict(sorted(kinds.items())),
        "actions": [
            {k: a[k] for k in ("kind", "status", "proposed_at", "decided_at")}
            for a in sorted(actions, key=lambda a: a["proposed_at"])
        ],
        "first_lift_at": first_lift,
        "hold_proposals_after_lift": len(after),
        "analyst": record["analyst"],
    }


def ollama_url(path: str, default: str) -> str:
    return default if path == "model" else UNREACHABLE_MODEL


def budget_left(started: float, now: float, max_minutes: float, per_run_minutes: float = PER_RUN_MINUTES) -> bool:
    """True when another run is expected to finish inside the part's time budget."""
    return (now - started) / 60.0 + per_run_minutes <= max_minutes


# ---- when the fault ends ---------------------------------------------------------------------------------------------


def restore_count(scenario: Any) -> int:
    """How many steps of the scenario end a fault (an outage switched off, or a default profile put back)."""
    return sum(
        1
        for s in scenario.steps
        if (isinstance(s, ControlStep) and not s.outage)
        or (isinstance(s, ProfileStep) and s.profile == ProfileStep.default_profile(s.processor))
    )


class FaultClient(RelayClient):
    """The load generator's client, counting the calls that end a fault so the analyst knows when the outage is over."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.restores = 0

    def set_outage(self, processor: str, enabled: bool) -> int:
        status = super().set_outage(processor, enabled)
        if not enabled:
            self.restores += 1
        return status

    def set_profile(self, processor: str, profile: dict) -> int:
        status = super().set_profile(processor, profile)
        if profile == ProfileStep.default_profile(processor):
            self.restores += 1
        return status


# ---- the analyst -----------------------------------------------------------------------------------------------------


class Analyst:
    """Approves pending actions and ends the run; talks to Relay through `api` (the HTTP class below, or a fake).

    `api` offers incidents(), runs(), run(id), approve(run_id, action_id) and reject(run_id, action_id, reason) -> HTTP
    status, holds() and lift(id).
    """

    def __init__(
        self,
        api: Any,
        clock: Callable[[], float],
        settle_seconds: float = 90.0,
        quiet_seconds: float = 25.0,
        post_seconds: float = 420.0,
        reject_holds: bool = True,
        stamp: Callable[[], str] | None = None,
    ) -> None:
        self.api = api
        self.clock = clock
        self.settle_seconds = settle_seconds
        self.quiet_seconds = quiet_seconds
        self.post_seconds = post_seconds
        self.reject_holds = reject_holds  # False: only lift the hold after the fault, never reject a later one (REL-77)
        self.stamp = stamp or now_iso
        self.events: list[dict[str, Any]] = []
        self.holds_lifted = 0
        self.incidents: list[dict[str, Any]] = []
        self.runs: list[dict[str, Any]] = []
        self._decided: set[str] = set()
        self._signature: Any = None
        self._last_change = clock()

    def poll(self, fault_over: bool) -> None:
        self.incidents = list(self.api.incidents())
        self.runs = list(self.api.runs())
        for item in self.runs:
            if not item.get("pending_action_count"):
                continue
            for action in self.api.run(item["id"]).get("actions", []):
                if action["status"] != "pending" or action["id"] in self._decided:
                    continue
                self._decided.add(action["id"])
                event = {"run_id": item["id"], "action_id": action["id"], "kind": action["kind"]}
                if fault_over and self.reject_holds and action["kind"] == "hold_processor":
                    # A hold protects traffic during an outage; once it is over a person would decline another one.
                    event |= {
                        "event": "reject",
                        "http_status": self.api.reject(item["id"], action["id"], HOLD_OVER_REASON),
                    }
                else:
                    event |= {"event": "approve", "http_status": self.api.approve(item["id"], action["id"])}
                self.events.append(event)
        if fault_over:
            for hold in self.api.holds():
                self.api.lift(hold["id"])
                self.holds_lifted += 1
                self.events.append(
                    {
                        "event": "lift_hold",
                        "hold_id": hold["id"],
                        "processor": hold.get("processor"),
                        "at": self.stamp(),
                    }
                )
        signature = (
            len(self.incidents),
            tuple((r["id"], r["status"], r.get("step_count"), r.get("pending_action_count")) for r in self.runs),
            len(self.events),
        )
        if signature != self._signature:
            self._signature = signature
            self._last_change = self.clock()

    @property
    def approved(self) -> int:
        return sum(1 for e in self.events if e["event"] == "approve" and e["http_status"] == 200)

    def finished(self, generator_done_at: float | None) -> str | None:
        """Why the run can stop, or None. `generator_done_at` is the clock time the load ended (None: still running)."""
        if generator_done_at is None:
            return None
        now = self.clock()
        if not self.incidents:
            return "quiet" if now - generator_done_at >= self.quiet_seconds else None
        final = {r["incident_id"] for r in self.runs if r.get("is_final")}
        if all(i["id"] in final for i in self.incidents):
            return "completed"
        if now - self._last_change >= self.settle_seconds:
            return "settled"
        if now - generator_done_at >= self.post_seconds:
            return "time_limit"
        return None


# ---- recording -------------------------------------------------------------------------------------------------------


def _cut(text: Any) -> Any:
    return text[:TEXT_LIMIT] if isinstance(text, str) else text


def _compact_output(kind: str, output: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: (_cut(v) if isinstance(v, str) else v) for k, v in output.items() if k not in ("model_wording", "reasoning")
    }
    if "model_wording" in output:
        out["model_wording_kept"] = bool(output["model_wording"])
    answer = output.get("model_answer")
    if isinstance(answer, dict):
        out["model_answer"] = {k: answer.get(k) for k in ("cause", "severity")}
    return out


def compact_run(detail: dict[str, Any]) -> dict[str, Any]:
    """One agent run as recorded: no step inputs, no free model text beyond a short rationale, no payment data."""
    steps = [
        {
            "seq": s["seq"],
            "attempt": s["attempt"],
            "kind": s["kind"],
            "output": _compact_output(s["kind"], s["output"]),
            "rationale": _cut(s["rationale"]),
            "source": s["source"],
            "model": s["model"],
            "fallback_reason": s["fallback_reason"],
            "confidence": s["confidence"],
            "duration_ms": s["duration_ms"],
            "created_at": s["created_at"],
        }
        for s in detail["steps"]
    ]
    actions = [
        {
            "id": a["id"],
            "kind": a["kind"],
            "params": a["params"],
            "status": a["status"],
            "confidence": a["confidence"],
            "proposed_at": a["proposed_at"],
            "decided_at": a["decided_at"],
            "decided_by": a["decided_by"],
            "decision_reason": a["decision_reason"],
            "executed_at": a["executed_at"],
            "result": a["result"],
            "model_wording_kept": bool(a.get("model_wording")),
        }
        for a in detail["actions"]
    ]
    return {
        "id": detail["id"],
        "incident_id": detail["incident_id"],
        "status": detail["status"],
        "attempt": detail.get("attempt"),
        "severity": detail["severity"],
        "cause": detail["cause"],
        "confidence": detail["confidence"],
        "started_at": detail["started_at"],
        "finished_at": detail["finished_at"],
        "steps": steps,
        "actions": actions,
    }


INCIDENT_FIELDS = (
    "id",
    "processor",
    "status",
    "source",
    "opened_at",
    "recovered_at",
    "triaged_at",
    "resolved_at",
    "affected_count",
)


def compact_incident(incident: dict[str, Any]) -> dict[str, Any]:
    return {k: incident.get(k) for k in INCIDENT_FIELDS}


def build_record(
    spec: RunSpec,
    labels: dict[str, Any],
    *,
    model_name: str | None,
    started_at: str,
    finished_at: str,
    generator: dict[str, Any],
    incidents: list[dict[str, Any]],
    details: list[dict[str, Any]],
    analyst: dict[str, Any],
) -> dict[str, Any]:
    return {
        "format": RECORD_FORMAT,
        "synthetic": True,
        "scenario": spec.scenario,
        "path": spec.path,
        "repeat": spec.repeat,
        "seed": labels["seed"],
        "rate": labels["rate"],
        "model": model_name if spec.path == "model" else None,
        "started_at": started_at,
        "finished_at": finished_at,
        "generator": generator,
        "incidents": sorted((compact_incident(i) for i in incidents), key=lambda i: i["opened_at"]),
        "agent_runs": sorted((compact_run(d) for d in details), key=lambda r: r["started_at"]),
        "analyst": analyst,
    }


# ---- the stack and the HTTP side (not unit-tested: they need Docker) ----------------------------------------------


def setting(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value else default


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def compose(args: list[str], ollama: str | None = None) -> None:
    env = {**os.environ}
    if ollama:
        env["OLLAMA_URL"] = ollama
    result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
        ["docker", "compose", *args],  # noqa: S607 - docker from PATH is intended
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.exit(f"FAIL docker compose {' '.join(args)} exited {result.returncode}: {(result.stderr or '')[-1200:]}")


class HttpApi:
    """The public API calls the analyst needs (the same routes the console reaches through its server routes)."""

    def __init__(self, api_url: str, key: str) -> None:
        self.url = api_url.rstrip("/")
        self.headers = {"X-API-Key": key, "Content-Type": "application/json"}

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        status, text = urllib_transport(method, f"{self.url}{path}", self.headers, data)
        try:
            return status, json.loads(text)
        except ValueError:
            return status, {}

    def incidents(self) -> list[dict[str, Any]]:
        return self._call("GET", "/incidents?limit=100")[1].get("items", [])

    def runs(self) -> list[dict[str, Any]]:
        return self._call("GET", "/agent/runs")[1].get("items", [])

    def run(self, run_id: str) -> dict[str, Any]:
        return self._call("GET", f"/agent/runs/{run_id}")[1]

    def approve(self, run_id: str, action_id: str) -> int:
        return self._call("POST", f"/agent/runs/{run_id}/actions/{action_id}/approve", {"decided_by": "eval-analyst"})[
            0
        ]

    def reject(self, run_id: str, action_id: str, reason: str) -> int:
        return self._call("POST", f"/agent/runs/{run_id}/actions/{action_id}/reject", {"reason": reason})[0]

    def holds(self) -> list[dict[str, Any]]:
        return self._call("GET", "/routing/holds")[1].get("active", [])

    def lift(self, hold_id: str) -> int:
        return self._call("POST", f"/routing/holds/{hold_id}/lift", {"lifted_by": "eval-analyst"})[0]


def warm_model(host_url: str) -> None:
    """Load the model before a run so the first classify step does not time out on a cold start (best effort)."""
    body = json.dumps({"model": MODEL_NAME, "prompt": "Reply with OK.", "stream": False, "options": {"num_predict": 2}})
    request = urllib.request.Request(  # noqa: S310 - the host Ollama address, http only
        f"{host_url}/api/generate", data=body.encode(), method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:  # noqa: S310
            log(f"model warm-up: HTTP {response.status}")
    except OSError as error:
        log(f"model warm-up failed ({type(error).__name__}); the first answers may fall back")


def fault_over(client: FaultClient, scenario: Any) -> bool:
    needed = restore_count(scenario)
    return needed > 0 and client.restores >= needed


def execute(
    spec: RunSpec, labels: dict[str, Any], out_dir: Path, args: argparse.Namespace, trial: bool = False
) -> Path:
    key = setting("RELAY_API_KEY")
    if not key:
        sys.exit("RELAY_API_KEY must be set in the environment")
    api_url = "http://127.0.0.1:" + str(setting("API_HOST_PORT", "8000"))
    control_url = "http://127.0.0.1:" + str(setting("SIM_CONTROL_HOST_PORT", "8101"))
    log(f"{run_name(spec)}: fresh stack")
    compose(["down", "-v"])
    compose(
        ["up", "-d", "--wait", *(["--build"] if args.build else [])],
        ollama_url(spec.path, setting("OLLAMA_URL", DEFAULT_OLLAMA_URL) or DEFAULT_OLLAMA_URL),
    )
    if spec.path == "model":
        warm_model(args.ollama_host_url)
    api = HttpApi(api_url, key)
    analyst = Analyst(api, time.monotonic, reject_holds=not trial)
    scenario = SCENARIOS[spec.scenario]
    client = FaultClient(api_url, control_url, key)
    outcome: dict[str, Any] = {"sent": 0, "error": None}

    def load() -> None:
        try:
            result = run_scenario(
                scenario, client, labels["seed"], float(labels["rate"]), drain_timeout=DRAIN_TIMEOUT_SECONDS
            )
            outcome["sent"] = result.sent
            outcome["statuses"] = {str(k): v for k, v in sorted(result.statuses.items())}
            outcome["unreachable"] = result.unreachable
        except Exception as error:  # noqa: BLE001 - recorded, the run is still scored
            outcome["error"] = f"{type(error).__name__}: {error}"[:300]

    started_at = now_iso()
    thread = threading.Thread(target=load, daemon=True)
    thread.start()
    done_at: float | None = None
    reason: str | None = None
    while reason is None:
        analyst.poll(fault_over(client, scenario))
        if done_at is None and not thread.is_alive():
            done_at = time.monotonic()
            log(f"{run_name(spec)}: load finished ({outcome['sent']} payments)")
        reason = analyst.finished(done_at)
        if reason is None:
            time.sleep(1.0)
    analyst.poll(fault_over(client, scenario))
    details = [api.run(r["id"]) for r in api.runs()]
    record = build_record(
        spec,
        labels,
        model_name=MODEL_NAME,
        started_at=started_at,
        finished_at=now_iso(),
        generator=outcome,
        incidents=api.incidents(),
        details=details,
        analyst={
            "approved": analyst.approved,
            "holds_lifted": analyst.holds_lifted,
            "stopped": reason,
            "events": analyst.events,
        },
    )
    if trial:
        path = write_record(out_dir, spec, trial_record(record), TRIAL_NAME)
    else:
        path = write_record(out_dir, spec, record)
    log(f"{run_name(spec)}: recorded ({reason}), {len(record['incidents'])} incidents, {len(details)} agent runs")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the agent evaluation and record each run")
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    parser.add_argument("--max-minutes", type=float, default=100.0, help="stop starting runs near this limit")
    parser.add_argument("--only", help="run one scenario")
    parser.add_argument(
        "--trial",
        action="store_true",
        help="one outage-story model run whose analyst only lifts the hold after the fault (REL-77 trial)",
    )
    parser.add_argument("--dry-run", action="store_true", help="list the runs left and stop")
    parser.add_argument("--build", action="store_true", help="rebuild the images on the first start")
    parser.add_argument("--ollama-host-url", default=setting("OLLAMA_HOST_URL", "http://127.0.0.1:11434"))
    args = parser.parse_args(argv)
    labels = load_labels()
    if args.trial:
        out = args.out if args.out != OUT_DIR else TRIAL_DIR
        execute(RunSpec(*TRIAL_SPEC), labels, out, args, trial=True)
        return 0
    plan = [s for s in plan_runs(labels) if args.only in (None, s.scenario)]
    todo = remaining(plan, args.out)
    log(f"{len(plan) - len(todo)} of {len(plan)} runs recorded; {len(todo)} left")
    if args.dry_run:
        for spec in todo:
            print(run_name(spec))
        return 0 if not todo else 3
    started = time.monotonic()
    for spec in todo:
        if not budget_left(started, time.monotonic(), args.max_minutes):
            log("part budget reached; run the command again to continue")
            return 3
        execute(spec, labels, args.out, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
