"""REL-70: severity rules (ADR-0019 decision 4), confidence (decision 5) and the model cross-check."""

from datetime import timedelta

import pytest

from app.agent.classify import build_prompt, classify, confidence_for, rules_severity
from tests.agent.helpers import NOW, FakeModel, facts, linked_events


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"linked": 9}, "SEV3"),
        ({"linked": 10}, "SEV2"),
        ({"linked": 49}, "SEV2"),
        ({"linked": 50}, "SEV1"),
        ({"linked": 12, "both_avoided": True}, "SEV1"),
        ({"linked": 3, "both_avoided": True}, "SEV1"),  # SEV1 is checked before SEV3
        ({"linked": 60, "recovered_at": NOW}, "SEV1"),
        ({"linked": 20, "recovered_at": NOW}, "SEV3"),  # recorded before the run started (NOW + 5 s)
        ({"linked": 20, "recovered_at": NOW + timedelta(seconds=10)}, "SEV2"),  # recovered after the run began
        ({"linked": 0, "processor": None, "source": "manual", "events": []}, "SEV3"),
        ({"linked": 30, "processor": None, "source": "manual"}, "SEV3"),
        ({"linked": 30, "processor": "A", "source": "manual"}, "SEV2"),  # manual but names a processor
    ],
)
def test_rules_severity_follows_the_adr_order(changes: dict[str, object], expected: str) -> None:
    assert rules_severity(facts(**changes)) == expected


@pytest.mark.parametrize(
    ("cause", "failures", "agreement", "expected"),
    [
        ("outage", 10, "agree", "high"),
        ("mixed", 10, "agree", "high"),
        ("outage", 10, "not_used", "high"),
        ("timeouts", 25, "not_used", "high"),
        ("mixed", 10, "not_used", "medium"),  # not a single reason
        ("outage", 9, "agree", "medium"),
        ("outage", 3, "agree", "medium"),
        ("outage", 2, "agree", "low"),
        ("outage", 2, "not_used", "low"),
        ("mixed", 12, "disagree", "low"),
        ("outage", 12, "disagree", "medium"),
        ("mixed", 5, "disagree", "low"),
    ],
)
def test_confidence_is_computed_from_the_adr_rules(cause: str, failures: int, agreement: str, expected: str) -> None:
    assert confidence_for(cause, failures, agreement) == expected


GOOD = {"cause": "outage", "severity": "SEV2", "reasoning": "Every failure was an outage on Processor A."}


def test_the_model_answer_is_kept_when_cause_and_severity_agree() -> None:
    model = FakeModel(GOOD)
    result = classify(facts(linked=12), model)
    assert (result.source, result.model, result.fallback_reason) == ("model", "fake-model", None)
    assert (result.cause, result.severity) == ("outage", "SEV2")
    assert result.rationale == GOOD["reasoning"]
    assert result.confidence == "high"
    assert result.confidence_inputs == {"agreement": "agree", "cause": "outage", "failures_linked": 12}
    assert len(model.prompts) == 1


def test_a_different_cause_uses_the_rules_answer() -> None:
    result = classify(facts(linked=12), FakeModel({**GOOD, "cause": "timeouts"}))
    assert (result.source, result.model, result.fallback_reason) == ("rules", None, "cause_mismatch")
    assert (result.cause, result.severity) == ("outage", "SEV2")
    assert result.model_answer is not None and result.model_answer["cause"] == "timeouts"
    assert result.confidence_inputs["agreement"] == "disagree"


def test_a_different_severity_uses_the_rules_answer() -> None:
    result = classify(facts(linked=12), FakeModel({**GOOD, "severity": "SEV1"}))
    assert (result.source, result.fallback_reason, result.severity) == ("rules", "severity_mismatch", "SEV2")


def test_a_cause_mismatch_is_reported_before_a_severity_mismatch() -> None:
    result = classify(facts(linked=12), FakeModel({"cause": "mixed", "severity": "SEV3", "reasoning": "x"}))
    assert result.fallback_reason == "cause_mismatch"


@pytest.mark.parametrize("reason", ["model_timeout", "model_unreachable", "model_error"])
def test_an_unavailable_model_gives_the_rules_answer_with_the_clients_reason(reason: str) -> None:
    result = classify(facts(linked=12), FakeModel(raises=reason))
    assert (result.source, result.model, result.fallback_reason) == ("rules", None, reason)
    assert (result.cause, result.severity, result.confidence) == ("outage", "SEV2", "high")
    assert result.confidence_inputs["agreement"] == "not_used"
    assert result.rationale  # a rules sentence


@pytest.mark.parametrize(
    "raw", ["not json", "[1, 2]", '{"cause": "outage"}', '{"cause": 1, "severity": "SEV2", "reasoning": "x"}']
)
def test_unparseable_or_incomplete_output_is_model_error(raw: str) -> None:
    result = classify(facts(linked=12), FakeModel(raw))
    assert (result.source, result.fallback_reason) == ("rules", "model_error")


def test_without_a_model_the_run_uses_rules_with_model_unreachable() -> None:
    result = classify(facts(linked=12), None)
    assert (result.source, result.fallback_reason) == ("rules", "model_unreachable")


def test_no_linked_events_means_no_model_call() -> None:
    model = FakeModel(GOOD)
    result = classify(facts(linked=0, events=[], processor=None, source="manual"), model)
    assert model.prompts == []
    assert (result.source, result.cause, result.severity, result.fallback_reason) == (
        "rules",
        "none",
        "SEV3",
        "no_linked_events",
    )


def test_mixed_failures_have_the_mixed_cause() -> None:
    events = linked_events(6, "outage") + linked_events(6, "timeout")
    result = classify(facts(linked=12, events=events), FakeModel({**GOOD, "cause": "mixed"}))
    assert (result.cause, result.source) == ("mixed", "model")


def test_the_prompt_lists_facts_but_no_payment_identity() -> None:
    prompt = build_prompt(facts(linked=12))
    assert "Processor: A" in prompt and "SEV1" in prompt
    assert "p0" not in prompt  # payment ids are not sent


# --- the prompt gives the definitions and the run's numbers (REL-77) ------------------------------------------------


def test_the_prompt_states_the_severity_rules_in_order_with_their_numbers() -> None:
    prompt = build_prompt(facts(linked=12))
    rules = prompt[prompt.index("Severity rules") : prompt.index("Facts:")]
    assert rules.index("SEV1") < rules.index("SEV3") < rules.index("SEV2")
    assert "50 or more" in rules and "fewer than 10" in rules
    assert "both processors" in rules and "recovery" in rules and "manual" in rules
    assert "first rule that applies" in rules


def test_the_prompt_states_the_cause_rules() -> None:
    prompt = build_prompt(facts(linked=12))
    causes = prompt[prompt.index("Cause rules") : prompt.index("Severities:")]
    assert '"outage"' in causes and '"timeouts"' in causes and '"mixed"' in causes
    assert "only outage" in causes and "only timeout" in causes


def test_the_prompt_gives_this_runs_numbers() -> None:
    events = linked_events(6, "outage") + linked_events(4, "timeout")
    run = facts(
        linked=10,
        events=events,
        failure_counts={"outage": 6, "timeout": 4},
        both_avoided=True,
        recovered_at=NOW,
        processor=None,
        source="manual",
    )
    numbers = build_prompt(run).split("Facts:")[1]
    assert "Linked payments: 10" in numbers
    assert "6 payments with outage" in numbers and "4 payments with timeout" in numbers
    assert "Both processors avoided at once: yes" in numbers
    assert "Recovery recorded before this run started: yes" in numbers
    assert "Manual incident with no processor: yes" in numbers
    again = build_prompt(facts(linked=12)).split("Facts:")[1]
    assert "Both processors avoided at once: no" in again
    assert "Recovery recorded before this run started: no" in again
    assert "Manual incident with no processor: no" in again


def test_the_prompt_never_carries_a_description_or_payment_id() -> None:
    run = facts(linked=12)
    prompt = build_prompt(run)
    assert "description" not in prompt.lower()
    assert all(event.payment_id not in prompt for event in run.events)
