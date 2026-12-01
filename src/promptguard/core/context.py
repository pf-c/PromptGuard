"""Execution context and assertion evaluator protocol for suite runs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from promptguard.config import TestCaseConfig
from promptguard.core.models import EvaluationOutcome
from promptguard.execution.concurrency import ConcurrencyController
from promptguard.execution.rate_limiter import ProviderRateLimiter
from promptguard.providers.base import NormalizedResponse
from promptguard.providers.registry import ProviderRegistry

type AssertionEvaluator = Callable[[TestCaseConfig, NormalizedResponse], EvaluationOutcome]


def default_evaluator(
    test_case: TestCaseConfig,
    response: NormalizedResponse,
) -> EvaluationOutcome:
    """Default no-op evaluator used before Phase 4 deterministic assertions are wired."""
    del test_case, response
    return EvaluationOutcome(passed=True)


@dataclass(slots=True)
class ExecutionContext:
    """Shared execution dependencies scoped to a single SuiteRunner.run invocation."""

    registry: ProviderRegistry
    concurrency: ConcurrencyController
    rate_limiter: ProviderRateLimiter
    evaluator: AssertionEvaluator = default_evaluator
    retry_base_delay: float = 1.0
    max_retry_delay: float = 60.0
