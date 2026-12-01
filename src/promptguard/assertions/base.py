"""Assertion interfaces, result models, and deterministic scoring."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from promptguard.config import AssertionConfig, AssertionSeverity, TestCaseConfig

if TYPE_CHECKING:
    from promptguard.assertions.registry import AssertionRegistry
    from promptguard.core.models import EvaluationOutcome
    from promptguard.providers.base import NormalizedResponse


@dataclass(frozen=True, slots=True)
class AssertionResult:
    """Structured result for a single deterministic assertion evaluation."""

    assertion_type: str
    passed: bool
    expected: Any
    actual: Any
    failure_reason: str | None = None
    weight: float = 1.0
    critical: bool = False
    severity: AssertionSeverity = "error"


type AssertionEvaluatorFn = Callable[[AssertionConfig, str], AssertionResult]


def evaluate_assertions(
    test_case: TestCaseConfig,
    response: NormalizedResponse,
    *,
    registry: AssertionRegistry | None = None,
) -> EvaluationOutcome:
    """Evaluate all assertions on a test case and compute weighted score and pass status."""
    from promptguard.assertions.registry import default_registry
    from promptguard.core.models import EvaluationOutcome

    if not test_case.assertions:
        return EvaluationOutcome(
            passed=True,
            score=1.0,
            failure_reason=None,
            assertion_results=(),
        )

    active_registry = registry if registry is not None else default_registry
    results = tuple(
        active_registry.get(assertion.type)(assertion, response.text)
        for assertion in test_case.assertions
    )

    total_weight = sum(result.weight for result in results)
    if total_weight > 0.0:
        passed_weight = sum(result.weight for result in results if result.passed)
        score = passed_weight / total_weight
    else:
        score = 1.0 if all(result.passed for result in results) else 0.0

    blocking_failures = [
        result
        for result in results
        if (not result.passed) and (result.severity == "error" or result.critical)
    ]
    passed = len(blocking_failures) == 0

    failure_reason: str | None = None
    if not passed:
        reasons = [result.failure_reason for result in blocking_failures if result.failure_reason]
        if not reasons:
            reasons = [
                result.failure_reason
                for result in results
                if (not result.passed) and result.failure_reason
            ]
        failure_reason = "; ".join(reasons) if reasons else "Assertion failed"

    return EvaluationOutcome(
        passed=passed,
        score=score,
        failure_reason=failure_reason,
        assertion_results=results,
    )
