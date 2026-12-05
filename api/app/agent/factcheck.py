"""Fact check of the model's wording (REL-71, ADR-0019 decision 8).

Matching labels do not make prose true: the REL-70 live check kept a model answer whose reasoning said "no failover
occurred" although failover worked. The action's `rationale` is therefore always the rules sentence, and the model's
reasoning is kept in `model_wording` only when it contradicts no stored fact. The check is deterministic and
conservative: a false positive drops wording, which is safe, a false negative would show a wrong sentence, so the
patterns lean to dropping. It covers four facts, in this order, and returns the first one contradicted:

- `failover`: a claim that failover did not happen ("no failover", "without failover", "failover did not ...",
  "did not fail over", "failover never occurred") when the other processor carried traffic in the incident window (a
  `payment.routed` health sample with the other processor `preferred`, or a payment routed to it); and the reverse, a
  claim that it happened ("failover occurred", "failed over", "traffic was rerouted to ...") when it did not. A
  negated claim is removed before the positive patterns are tried, so "no failover occurred" is one negative claim.
- `recovery`: "no recovery", "not recovered", "recovery was not recorded", "without a recovery" when recovery is
  recorded, and "recovered", "recovery was recorded", "back to normal" when it is not.
- `processor`: the other processor named as the failing one ("Processor B failed", "is down", "was failing", "the
  outage was on Processor B"), judged against the incident's processor. Skipped for an incident with no processor.
- `both_processors`: "no healthy processor remained", "neither processor was healthy", "both processors were down /
  avoided / failing" when no `payment.routed` event in the window saw both processors `avoided` (`both_avoided`); and
  "both processors were operational / healthy / working" whenever the incident's processor failed (any incident that
  names one). The reverse (a claim that one processor stayed healthy) is not checked.
- `count`: any number directly before "payment(s)" (with at most one word between, "8 outage payments") that equals
  none of the stored counts: linked payments, each failure reason's count, re-drivable payments.

The check never touches the database and never reads a payment: it works on the text and `RunFacts`.
"""

import re
from dataclasses import dataclass

from app.agent.classify import ClassifyResult
from app.agent.facts import RunFacts

REASONING_CONTRADICTION = "reasoning_contradiction"

_NO_FAILOVER = [
    r"\bno (?:automatic )?fail ?over\b",
    r"\bwithout (?:a |any )?fail ?over\b",
    r"\bfail ?over (?:did not|didn't|has not|hasn't|had not|never|was not|wasn't|is not|isn't|failed)\b",
    r"\b(?:did not|didn't|never|has not|hasn't|not) (?:yet )?fail(?:ed)? over\b",
]
_FAILOVER = [
    r"\bfail ?over (?:occurred|happened|worked|succeeded|took place|kicked in|was triggered|moved|routed|carried)\b",
    r"\bfailed over\b",
    r"\b(?:traffic|payments?) (?:was |were )?(?:rerouted|shifted|moved|redirected|routed) to\b",
]
_NOT_RECOVERED = [
    r"\bno (?:recorded )?recovery\b",
    r"\bnot (?:yet )?(?:fully )?recovered\b",
    r"\brecovery (?:is |was |has )?(?:not|never) (?:yet )?(?:been )?(?:recorded|detected|confirmed)\b",
    r"\bwithout (?:a |any )?(?:recorded )?recovery\b",
]
_RECOVERED = [
    r"\brecovered\b",
    r"\brecovery (?:is |was |has been )?(?:recorded|detected|confirmed|complete)\b",
    r"\bback to normal\b",
]
_NONE_HEALTHY = [
    r"\bno (?:healthy|working|available|usable|operational) processors?\b",
    r"\bneither processor (?:was |is |were )?(?:healthy|working|available|usable|operational)\b",
    r"\bboth processors (?:were |was |are |had )?(?:down|avoided|failing|failed|unhealthy|degraded)\b",
]
_BOTH_OPERATIONAL = [
    r"\bboth processors (?:were |was |are )?(?:\w+ly )?(?:operational|healthy|working|fine|up|available)\b",
]
_COUNT = re.compile(r"(\d[\d,]*)\s+(?:[a-z_-]+\s+)?payments?\b")


def _claims(text: str, negative: list[str], positive: list[str]) -> tuple[bool, bool]:
    """(says no, says yes): negated claims are removed before the positive patterns are tried."""
    says_no = False
    for pattern in negative:
        if re.search(pattern, text):
            says_no = True
            text = re.sub(pattern, " ", text)
    return says_no, any(re.search(pattern, text) for pattern in positive)


def _failover_happened(facts: RunFacts, other: str) -> bool:
    return facts.routed_other > 0 or facts.health.get(other, {}).get("preferred", 0) > 0


def check_wording(text: str, facts: RunFacts) -> str | None:
    """The first stored fact `text` contradicts (see the module docstring for the names), else None."""
    lowered = " ".join(text.lower().split())
    other = {"A": "B", "B": "A"}.get(facts.processor or "")
    if other is not None:
        says_no, says_yes = _claims(lowered, _NO_FAILOVER, _FAILOVER)
        happened = _failover_happened(facts, other)
        if (says_no and happened) or (says_yes and not happened):
            return "failover"
    says_no, says_yes = _claims(lowered, _NOT_RECOVERED, _RECOVERED)
    recorded = facts.recovery_recorded or facts.recovered_at is not None
    if (says_no and recorded) or (says_yes and not recorded):
        return "recovery"
    if other is not None:
        name = other.lower()
        failing = (
            rf"\bprocessor {name}\s+(?:was |is |had |has |began |started |kept |remained )?"
            r"(?:failing|failed|down|unhealthy|degraded|erroring|timing out)\b",
            rf"\b(?:outage|failure|failures|errors?|timeouts?) (?:was |were )?(?:on|of|at|in) processor {name}\b",
        )
        if any(re.search(pattern, lowered) for pattern in failing):
            return "processor"
    if not facts.both_avoided and any(re.search(pattern, lowered) for pattern in _NONE_HEALTHY):
        return "both_processors"
    if facts.processor is not None and any(re.search(pattern, lowered) for pattern in _BOTH_OPERATIONAL):
        return "both_processors"
    stored = {facts.linked_count, facts.redrivable, *facts.failure_counts.values()}
    if any(int(number.replace(",", "")) not in stored for number in _COUNT.findall(lowered) if number.strip(",")):
        return "count"
    return None


@dataclass(frozen=True)
class Wording:
    """What the model said and what became of it: `text` is kept, `contradicted` names the fact that dropped it."""

    text: str | None = None
    contradicted: str | None = None
    model: str | None = None


def vet_wording(facts: RunFacts, result: ClassifyResult) -> Wording:
    """The model's reasoning when its answer was used (cause and severity agreed), checked against the facts."""
    if result.source != "model":
        return Wording()
    contradicted = check_wording(result.rationale, facts)
    if contradicted is not None:
        return Wording(None, contradicted, result.model)
    return Wording(result.rationale, None, result.model)
