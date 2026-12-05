"""REL-74: the seeded scenarios the agent evaluation runs (docs/evaluation/agent-evaluation.md).

Each scenario is short and drains before a switch like the others. The labels (expected cause, severity and actions)
live in eval/scenarios.json and come from the injected fault; these tests pin the faults themselves.
"""

from generator.scenarios import SCENARIOS, ControlStep, ProfileStep

EVAL_SCENARIOS = ("outage-story", "both-outage", "timeout-storm", "decline-spike", "quiet")


def test_every_evaluation_scenario_exists():
    for name in EVAL_SCENARIOS:
        assert name in SCENARIOS, f"missing scenario {name}"
        assert SCENARIOS[name].description


def test_outage_story_is_unchanged():
    story = SCENARIOS["outage-story"]
    assert story.default_count == 90
    assert story.steps == (ControlStep(25, "a", True), ControlStep(65, "a", False))


def test_both_outage_takes_both_processors_down_for_a_while():
    scenario = SCENARIOS["both-outage"]
    assert scenario.default_count == 90
    assert scenario.steps == (
        ControlStep(25, "a", True),
        ControlStep(35, "b", True),
        ControlStep(56, "b", False),
        ControlStep(65, "a", False),
    )
    # Both are down at once between payments 35 and 55.
    on_a = [s for s in scenario.steps if s.processor == "a"]
    on_b = [s for s in scenario.steps if s.processor == "b"]
    assert on_a[0].at_index < on_b[0].at_index < on_b[1].at_index < on_a[1].at_index


def test_timeout_storm_raises_a_timeout_rate_then_restores_the_default():
    scenario = SCENARIOS["timeout-storm"]
    assert scenario.default_count == 120
    start, end = scenario.steps
    assert isinstance(start, ProfileStep) and isinstance(end, ProfileStep)
    assert (start.at_index, start.processor, end.at_index, end.processor) == (25, "a", 85, "a")
    assert start.profile["timeout_rate"] == 0.6
    # Only the timeout rate differs from the default profile.
    expected = {**ProfileStep.default_profile("a"), "timeout_rate": 0.6}
    assert start.profile == expected
    assert end.profile == ProfileStep.default_profile("a")


def test_decline_spike_raises_declines_not_errors():
    scenario = SCENARIOS["decline-spike"]
    assert scenario.default_count == 90
    start, end = scenario.steps
    assert isinstance(start, ProfileStep) and isinstance(end, ProfileStep)
    assert (start.at_index, start.processor, end.at_index, end.processor) == (25, "a", 65, "a")
    default = ProfileStep.default_profile("a")
    assert start.profile["decline_rate"] >= 0.7
    # Nothing but the decline rate moves: a spike of declines is not a processor failure.
    assert {k: v for k, v in start.profile.items() if k != "decline_rate"} == {
        k: v for k, v in default.items() if k != "decline_rate"
    }
    assert end.profile == default


def test_quiet_has_no_fault():
    scenario = SCENARIOS["quiet"]
    assert scenario.default_count == 60
    assert scenario.steps == ()


def test_existing_scenarios_are_not_changed_by_rel_74():
    assert SCENARIOS["normal-day"].default_count == 200
    assert SCENARIOS["processor-a-outage"].steps == (ControlStep(100, "a", True), ControlStep(200, "a", False))
    degraded = SCENARIOS["processor-a-degraded"]
    assert degraded.default_count == 300
    assert degraded.steps[0].profile["timeout_rate"] == 0.35


def test_every_step_lies_inside_the_scenario():
    for name in EVAL_SCENARIOS:
        scenario = SCENARIOS[name]
        assert all(0 < step.at_index < scenario.default_count for step in scenario.steps), name
