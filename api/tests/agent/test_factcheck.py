"""REL-71 (ADR-0019 decision 8): the model's wording is kept only when it contradicts no stored fact."""

import pytest

from app.agent.factcheck import check_wording
from tests.agent.helpers import facts

FAILOVER = {"health": {"A": {"avoided": 4}, "B": {"preferred": 6}}, "routed_other": 5}
NO_FAILOVER = {"health": {"A": {"avoided": 4}}, "routed_other": 0}
RECOVERED = {"recovered_at": facts().opened_at}


def test_the_live_sentence_from_the_rel_70_check_is_dropped_when_failover_happened() -> None:
    text = "Processor A had 12 outage failures and Processor B was preferred. Despite this, no failover occurred."
    assert check_wording(text, facts(**FAILOVER)) == "failover"


@pytest.mark.parametrize(
    "text",
    [
        "There was no failover to Processor B.",
        "Processor A failed without failover.",
        "Failover did not happen.",
        "The failover did not take place.",
        "Traffic did not fail over.",
        "Failover never occurred.",
    ],
)
def test_a_claim_of_no_failover_is_dropped_when_the_other_processor_carried_traffic(text: str) -> None:
    assert check_wording(text, facts(**FAILOVER)) == "failover"


def test_a_failover_sample_alone_counts_as_traffic_on_the_other_processor() -> None:
    changed = facts(health={"B": {"preferred": 2}}, routed_other=0)
    assert check_wording("No failover occurred.", changed) == "failover"
    only_routed = facts(health={}, routed_other=3)
    assert check_wording("No failover occurred.", only_routed) == "failover"


@pytest.mark.parametrize(
    "text",
    ["Failover occurred and payments moved to Processor B.", "The payments failed over to Processor B."],
)
def test_a_claim_of_failover_is_dropped_when_none_happened(text: str) -> None:
    assert check_wording(text, facts(**NO_FAILOVER)) == "failover"


def test_failover_claims_that_agree_with_the_facts_are_kept() -> None:
    assert check_wording("Failover occurred and Processor B carried the traffic.", facts(**FAILOVER)) is None
    assert check_wording("No failover occurred; Processor B stayed idle.", facts(**NO_FAILOVER)) is None


@pytest.mark.parametrize(
    "text",
    ["No recovery has been recorded.", "Processor A has not recovered.", "Recovery was not recorded yet."],
)
def test_a_claim_of_no_recovery_is_dropped_when_recovery_is_recorded(text: str) -> None:
    assert check_wording(text, facts(**RECOVERED)) == "recovery"


@pytest.mark.parametrize("text", ["Processor A has recovered.", "Recovery was recorded for Processor A."])
def test_a_claim_of_recovery_is_dropped_when_none_is_recorded(text: str) -> None:
    assert check_wording(text, facts()) == "recovery"


def test_recovery_claims_that_agree_are_kept() -> None:
    assert check_wording("Processor A has recovered.", facts(**RECOVERED)) is None
    assert check_wording("No recovery has been recorded.", facts()) is None


@pytest.mark.parametrize(
    "text",
    ["Processor B failed.", "Processor B is down.", "The outage was on Processor B.", "processor b was failing."],
)
def test_naming_the_other_processor_as_the_failing_one_is_dropped(text: str) -> None:
    assert check_wording(text, facts(processor="A")) == "processor"


def test_the_failing_processor_may_be_named_and_the_other_may_be_named_as_healthy() -> None:
    text = "Processor A failed while Processor B stayed healthy and took the traffic."
    assert check_wording(text, facts(processor="A", **FAILOVER)) is None


def test_a_count_that_matches_no_stored_count_is_dropped() -> None:
    assert check_wording("47 payments were affected.", facts(linked=12)) == "count"
    assert check_wording("About 3 outage payments failed.", facts(linked=12)) == "count"


def test_counts_that_equal_a_stored_count_are_kept() -> None:
    f = facts(linked=12, redrivable=7, failure_counts={"outage": 8, "timeout": 4})
    text = "12 payments are linked, 8 outage payments and 4 timeout payments; 7 payments can be re-driven."
    assert check_wording(text, f) is None


def test_an_agreeing_text_is_kept() -> None:
    text = "Every failure was an outage on Processor A. Failover moved traffic to Processor B."
    assert check_wording(text, facts(**FAILOVER)) is None


# --- REL-71 live check: both processors ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "no healthy processor remained",
        "Despite these failures, no healthy processor remained.",
        "Neither processor was healthy.",
        "Both processors were down.",
    ],
)
def test_a_claim_that_no_healthy_processor_remained_is_dropped_when_both_were_not_avoided(text: str) -> None:
    assert check_wording(text, facts(both_avoided=False)) == "both_processors"


def test_that_claim_is_kept_when_both_processors_were_avoided() -> None:
    assert check_wording("No healthy processor remained.", facts(both_avoided=True)) is None


@pytest.mark.parametrize(
    "text",
    [
        "it occurred during a time when both processors were operational",
        "Both processors were healthy at the time.",
        "Both processors are working normally.",
    ],
)
def test_a_claim_that_both_processors_were_operational_is_dropped_when_the_incident_processor_failed(text: str) -> None:
    assert check_wording(text, facts(processor="A")) == "both_processors"
    assert check_wording(text, facts(processor="A", both_avoided=True)) == "both_processors"


def test_the_agreeing_live_sentences_are_kept() -> None:
    text = "Processor A failed while Processor B stayed healthy, so one healthy processor remained."
    assert check_wording(text, facts(processor="A", **FAILOVER)) is None
