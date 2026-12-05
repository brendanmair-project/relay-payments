"""deepeval metrics for the operations agent (REL-74, ADR-0019 decisions 6 and 9).

Each metric subclasses deepeval's `BaseMetric` and calls a plain function in `scoring.py`: no AI judge, no network, no
API key. Telemetry stays off (`eval/conftest.py` sets DEEPEVAL_TELEMETRY_OPT_OUT=1 before this module is imported).
A test case carries the recorded run and its label in `additional_metadata`, so the metric can recompute the score.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "1"

from deepeval.metrics import BaseMetric  # noqa: E402
from deepeval.test_case import LLMTestCase, SingleTurnParams  # noqa: E402

import scoring  # noqa: E402


def detection_case(record: dict[str, Any], label: dict[str, Any]) -> LLMTestCase:
    seen = sorted({i.get("processor") or "none" for i in record.get("incidents", [])})
    expected = sorted(e["processor"] for e in label.get("incidents", []))
    return LLMTestCase(
        input=f"{record['scenario']} / {record['path']} / repeat {record['repeat']}",
        actual_output="incidents on " + (", ".join(seen) or "no processor"),
        expected_output="incidents on " + (", ".join(expected) or "no processor"),
        additional_metadata={"record": record, "label": label},
    )


def incident_case(record: dict[str, Any], match: scoring.Match) -> LLMTestCase:
    run = match.run or {}
    return LLMTestCase(
        input=f"{record['scenario']} / {record['path']} / repeat {record['repeat']} / processor {match.expected['processor']}",
        actual_output=f"cause {run.get('cause')}, severity {run.get('severity')}",
        expected_output=f"cause {match.expected['cause']}",
        additional_metadata={
            "record": record,
            "label": {"incidents": [match.expected]},
            "processor": match.expected["processor"],
        },
    )


class _ScoreMetric(BaseMetric):
    """Shared plumbing: a 0 to 1 score from a plain function, passing at the threshold (default: all checks pass)."""

    name = "Agent check"
    _required_params = [SingleTurnParams.INPUT, SingleTurnParams.ACTUAL_OUTPUT]

    def __init__(self, threshold: float = 1.0) -> None:
        self.threshold = threshold
        self.async_mode = False
        self.verbose_mode = False
        self.include_reason = True

    def _score(self, test_case: LLMTestCase) -> tuple[float, str]:
        raise NotImplementedError

    def measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        self.score, self.reason = self._score(test_case)
        self.success = self.score >= self.threshold
        return self.score

    async def a_measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        return self.measure(test_case)

    def is_successful(self) -> bool:
        return bool(self.success)

    @property
    def __name__(self) -> str:  # deepeval reads the metric's name from this property
        return self.name


def _match(test_case: LLMTestCase) -> scoring.Match:
    meta = test_case.additional_metadata or {}
    return scoring.find_match(meta["record"], meta["label"], meta["processor"])


class DetectionMetric(_ScoreMetric):
    """An incident opened where the fault was injected (and none where it was not)."""

    name = "Incident detection"

    def _score(self, test_case: LLMTestCase) -> tuple[float, str]:
        meta = test_case.additional_metadata or {}
        return scoring.score_detection(meta["record"], meta["label"])


class _CaseMetric(_ScoreMetric):
    scorer: Callable[[scoring.Match], tuple[float, str]]

    def _score(self, test_case: LLMTestCase) -> tuple[float, str]:
        return type(self).scorer(_match(test_case))


class CauseMetric(_CaseMetric):
    """The agent's cause equals the injected fault's cause."""

    name = "Cause"
    scorer = staticmethod(scoring.score_cause)


class SeverityMetric(_CaseMetric):
    """The agent's severity equals ADR-0019 decision 4 evaluated on the run's stored facts."""

    name = "Severity"
    scorer = staticmethod(scoring.score_severity)


class ActionMetric(_CaseMetric):
    """The proposed actions follow the labelled action rules (first triage, allowlist, hold, resolve)."""

    name = "Recommended action"
    scorer = staticmethod(scoring.score_actions)


class StepCompletenessMetric(_CaseMetric):
    """Every evaluation has detect, gather, classify and recommend in order, each with a rationale and a source."""

    name = "Step completeness"
    scorer = staticmethod(scoring.score_steps)


CASE_METRICS = (CauseMetric, SeverityMetric, ActionMetric, StepCompletenessMetric)
