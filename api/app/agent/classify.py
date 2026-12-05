"""Classification (REL-70, ADR-0019 decisions 2, 4 and 5): rules decide, the model is cross-checked.

The cause is the incident summary's rules cause; the severity follows ADR-0019 decision 4 in order. The local model is
asked for cause, severity and reasoning as JSON and its answer is kept only when cause and severity both equal the
rules; otherwise the rules answer is used with `fallback_reason` `cause_mismatch` or `severity_mismatch` (ADR-0013), or
the client's reason when it is unavailable, or `model_error` for output that cannot be used. The prompt holds counts and
processor facts only: no payment description and no payment id (ADR-0012). The call is made by the caller with no
database transaction open; this module never touches the database.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.facts import RunFacts
from app.api.schemas import iso_utc
from app.explain.generate import CAUSE_MISMATCH, MODEL_UNREACHABLE
from app.explain.model import ModelClient, ModelUnavailable
from app.explain.prompt import parse_answer
from app.incidents.summary import NO_CAUSE, rules_cause

SEVERITIES = ("SEV1", "SEV2", "SEV3")
SEVERITY_MISMATCH = "severity_mismatch"
MODEL_ERROR = "model_error"
NO_LINKED_EVENTS = "no_linked_events"
SEV1_LINKED = 50  # ADR-0019 decision 4
SEV3_LINKED = 10
HIGH_FAILURES = 10  # ADR-0019 decision 5
LOW_FAILURES = 3

CAUSE_HELP = {
    "outage": "every linked failure was an outage",
    "timeouts": "every linked failure was a timeout",
    "mixed": "a mix of outages, timeouts or capture failures",
}
CAUSE_RULES = (
    '  "outage": the linked failures have only outage as their reason;\n'
    '  "timeouts": the linked failures have only timeout as their reason;\n'
    '  "mixed": any other mix of reasons (for example outage with timeout or capture failures).\n'
)
SEVERITY_HELP = {
    "SEV1": "no healthy processor remained, or 50 or more payments are linked",
    "SEV2": "one processor failed while failover kept payments moving",
    "SEV3": "fewer than 10 payments linked, recovery already recorded, or a manual incident with no processor",
}
SEVERITY_RULES = (
    "Check these in order and answer with the first rule that applies:\n"
    f'  1. "SEV1" when both processors were avoided at once, or {SEV1_LINKED} or more payments are linked.\n'
    f'  2. "SEV3" when fewer than {SEV3_LINKED} payments are linked, or recovery was recorded before this run '
    "started, or the incident was opened by a person (manual) and names no processor.\n"
    '  3. "SEV2" in every other case.\n'
)
INSTRUCTIONS = (
    "You are classifying one payment-processing incident for an operations analyst. Use only the facts below. Do not "
    "invent facts, counts or processors that are not listed.\n"
    "Answer with one JSON object and nothing else, with these keys:\n"
    '  "cause": the one key from the list of causes that matches the failures,\n'
    '  "severity": the one key from the list of severities that fits the facts,\n'
    '  "reasoning": two or three sentences saying why, citing the facts.\n'
)
ANSWER_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "cause": {"type": "string", "enum": list(CAUSE_HELP)},
        "severity": {"type": "string", "enum": list(SEVERITIES)},
        "reasoning": {"type": "string"},
    },
    "required": ["cause", "severity", "reasoning"],
}


@dataclass(frozen=True)
class ClassifyResult:
    cause: str
    severity: str
    source: str  # model or rules
    model: str | None
    fallback_reason: str | None
    rationale: str  # the kept model reasoning, else a rules sentence
    confidence: str
    confidence_inputs: dict[str, Any] = field(default_factory=dict)
    model_answer: dict[str, Any] | None = None  # what the model said, kept for the record when it was not used


def rules_severity(facts: RunFacts) -> str:
    """ADR-0019 decision 4, checked in this order."""
    if facts.both_avoided or facts.linked_count >= SEV1_LINKED:
        return "SEV1"
    recovered_first = facts.recovered_at is not None and facts.recovered_at < facts.run_started_at
    if facts.linked_count < SEV3_LINKED or recovered_first or (facts.source == "manual" and facts.processor is None):
        return "SEV3"
    return "SEV2"


def confidence_for(cause: str, failures: int, agreement: str) -> str:
    """ADR-0019 decision 5. `agreement` is `agree`, `disagree` or `not_used` (the model gave no usable answer)."""
    if failures < LOW_FAILURES or (agreement == "disagree" and cause == "mixed"):
        return "low"
    single_reason = cause in ("outage", "timeouts")
    if failures >= HIGH_FAILURES and (agreement == "agree" or (agreement == "not_used" and single_reason)):
        return "high"
    return "medium"


def _severity_reason(facts: RunFacts, severity: str) -> str:
    if severity == "SEV1":
        return "both processors were avoided at once" if facts.both_avoided else f"{facts.linked_count} payments linked"
    if severity == "SEV3":
        if facts.linked_count < SEV3_LINKED:
            return f"only {facts.linked_count} payments linked"
        if facts.recovered_at is not None and facts.recovered_at < facts.run_started_at:
            return "recovery was recorded before the run started"
        return "a manual incident that names no processor"
    return "one processor failed while failover kept payments moving"


def rules_rationale(facts: RunFacts, cause: str, severity: str) -> str:
    name = f"Processor {facts.processor}" if facts.processor else "The incident"
    kinds = ", ".join(f"{count} {reason}" for reason, count in sorted(facts.failure_counts.items())) or "no failures"
    return (
        f"{name}: {facts.linked_count} linked payments ({kinds}); the cause by rules is {cause}. "
        f"Severity {severity} because {_severity_reason(facts, severity)}."
    )


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def build_prompt(facts: RunFacts) -> str:
    """The rules (ADR-0019 decision 4 and the rules cause) and this run's numbers; no payment description or id."""
    causes = "\n".join(f'  "{c}": {text}' for c, text in CAUSE_HELP.items())
    severities = "\n".join(f'  "{s}": {text}' for s, text in SEVERITY_HELP.items())
    kinds = ", ".join(f"{count} payments with {reason}" for reason, count in sorted(facts.failure_counts.items()))
    health = "; ".join(
        f"Processor {p}: " + ", ".join(f"{state} {n}" for state, n in sorted(states.items()))
        for p, states in sorted(facts.health.items())
    )
    recovered_first = facts.recovered_at is not None and facts.recovered_at < facts.run_started_at
    facts_text = (
        f"Processor: {facts.processor}\n"
        f"Opened by: {facts.source}\n"
        f"Incident opened: {iso_utc(facts.opened_at)}\n"
        f"Recovered: {iso_utc(facts.recovered_at) if facts.recovered_at else 'not yet'}\n"
        f"Linked payments: {facts.linked_count} ({kinds or 'none'})\n"
        f"Routing health seen in the window (routed payments by state): {health or 'none'}\n"
        f"Both processors avoided at once: {_yes(facts.both_avoided)}\n"
        f"Recovery recorded before this run started: {_yes(recovered_first)}\n"
        f"Manual incident with no processor: {_yes(facts.source == 'manual' and facts.processor is None)}\n"
    )
    return (
        f"{INSTRUCTIONS}\nCauses:\n{causes}\n\nCause rules:\n{CAUSE_RULES}\n"
        f"Severities:\n{severities}\n\nSeverity rules:\n{SEVERITY_RULES}\n"
        f"Facts:\n{facts_text}"
    )


def _result(
    facts: RunFacts, cause: str, severity: str, reason: str | None, agreement: str, answer: dict[str, Any] | None
) -> ClassifyResult:
    inputs = {"agreement": agreement, "cause": cause, "failures_linked": facts.linked_count}
    return ClassifyResult(
        cause,
        severity,
        "rules",
        None,
        reason,
        rules_rationale(facts, cause, severity),
        confidence_for(cause, facts.linked_count, agreement),
        inputs,
        answer,
    )


def _ask(facts: RunFacts, model: ModelClient) -> dict[str, Any]:
    """The model's answer as a dict with string `cause`, `severity` and `reasoning`; ModelUnavailable otherwise."""
    bind: Any = getattr(model, "with_schema", None)
    client: ModelClient = bind(ANSWER_SCHEMA) if callable(bind) else model
    raw = client.generate(build_prompt(facts))
    try:
        answer = parse_answer(raw)
    except (ValueError, json.JSONDecodeError):
        raise ModelUnavailable(MODEL_ERROR) from None
    reasoning = answer.get("reasoning")
    if not all(isinstance(answer.get(key), str) for key in ("cause", "severity")):
        raise ModelUnavailable(MODEL_ERROR)
    if not isinstance(reasoning, str) or not reasoning.strip():
        raise ModelUnavailable(MODEL_ERROR)
    return {"cause": answer["cause"], "severity": answer["severity"], "reasoning": reasoning.strip()}


def classify(facts: RunFacts, model: ModelClient | None) -> ClassifyResult:
    cause = rules_cause(facts.events)
    severity = rules_severity(facts)
    if cause == NO_CAUSE:
        return _result(facts, cause, severity, NO_LINKED_EVENTS, "not_used", None)
    if model is None:
        return _result(facts, cause, severity, MODEL_UNREACHABLE, "not_used", None)
    try:
        answer = _ask(facts, model)
    except ModelUnavailable as unavailable:
        return _result(facts, cause, severity, unavailable.reason, "not_used", None)
    if answer["cause"] != cause:
        return _result(facts, cause, severity, CAUSE_MISMATCH, "disagree", answer)
    if answer["severity"] != severity:
        return _result(facts, cause, severity, SEVERITY_MISMATCH, "disagree", answer)
    return ClassifyResult(
        cause,
        severity,
        "model",
        model.name,
        None,
        answer["reasoning"],
        confidence_for(cause, facts.linked_count, "agree"),
        {"agreement": "agree", "cause": cause, "failures_linked": facts.linked_count},
        answer,
    )
