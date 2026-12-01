"""Shared domain models and execution configuration resolution."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING, Literal

from promptguard.assertions.base import AssertionResult
from promptguard.config import (
    FlakyConfig,
    GenerationParams,
    ProviderConfig,
    ProviderName,
    TestCaseConfig,
    TestSuiteConfig,
    merge_generation_params,
)
from promptguard.exceptions import ValidationIssue

if TYPE_CHECKING:
    from promptguard.providers.base import NormalizedResponse

ExecutionStatus = Literal["PASS", "FAIL", "FLAKY", "ERROR", "SKIPPED"]


@dataclass(frozen=True, slots=True)
class EvaluationOutcome:
    """Deterministic assertion evaluation result for a single response."""

    passed: bool
    score: float = 1.0
    failure_reason: str | None = None
    assertion_results: tuple[AssertionResult, ...] = ()


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    """Record of a single flaky test attempt, including API retry count."""

    attempt_number: int
    api_attempts: int
    status: Literal["PASS", "FAIL", "ERROR"]
    response: NormalizedResponse | None
    evaluation: EvaluationOutcome | None
    error_type: str | None
    error_message: str | None
    duration_ms: float


@dataclass(frozen=True, slots=True)
class TestExecutionResult:
    """Aggregated execution result for a single (test_case, provider) pair."""

    test_id: str
    provider_id: str
    provider: ProviderName
    model: str
    status: ExecutionStatus
    attempts: tuple[AttemptRecord, ...]
    final_response: NormalizedResponse | None
    duration_ms: float


@dataclass(frozen=True, slots=True)
class SuiteExecutionResult:
    """Aggregated execution result for an entire test suite run."""

    suite_name: str
    results: tuple[TestExecutionResult, ...]
    total_duration_ms: float
    aborted: bool = False


class ExitCode(IntEnum):
    """CLI exit codes defined by PromptGuard."""

    SUCCESS = 0
    ASSERTION_FAILURE = 1
    CONFIG_ERROR = 2
    PROVIDER_ERROR = 3
    INTERNAL_ERROR = 4


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """Explicit provider capability constraints for pre-execution validation."""

    supports_seed: bool
    min_temperature: float
    max_temperature: float
    supports_top_p: bool = True
    supports_max_tokens: bool = True


PROVIDER_CAPABILITIES: dict[ProviderName, ProviderCapabilities] = {
    "openai": ProviderCapabilities(
        supports_seed=True,
        min_temperature=0.0,
        max_temperature=2.0,
    ),
    "anthropic": ProviderCapabilities(
        supports_seed=False,
        min_temperature=0.0,
        max_temperature=1.0,
    ),
    "gemini": ProviderCapabilities(
        supports_seed=True,
        min_temperature=0.0,
        max_temperature=2.0,
    ),
}


@dataclass(frozen=True, slots=True)
class ResolvedExecutionConfig:
    """Merged execution configuration for a single (test_case, provider) pair."""

    test_id: str
    provider_id: str
    provider: ProviderName
    model: str
    timeout: float
    max_retries: int
    flaky: FlakyConfig
    parameters: GenerationParams


@dataclass(frozen=True, slots=True)
class SuiteLoadResult:
    """Result of loading and validating a test suite."""

    suite: TestSuiteConfig
    warnings: list[ValidationIssue]


DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 0


def resolve_execution_config(
    suite: TestSuiteConfig,
    test_case: TestCaseConfig,
    provider: ProviderConfig,
) -> ResolvedExecutionConfig:
    """Resolve effective execution parameters: test_case > provider > suite defaults."""
    defaults = suite.defaults
    timeout = (
        defaults.timeout
        if defaults is not None and defaults.timeout is not None
        else DEFAULT_TIMEOUT_SECONDS
    )
    max_retries = (
        defaults.max_retries
        if defaults is not None and defaults.max_retries is not None
        else DEFAULT_MAX_RETRIES
    )
    flaky = (
        test_case.flaky
        if test_case.flaky is not None
        else (
            defaults.flaky
            if defaults is not None and defaults.flaky is not None
            else FlakyConfig()
        )
    )
    parameters = merge_generation_params(
        defaults=defaults.parameters if defaults is not None else None,
        provider=provider.parameters,
        test_case=test_case.parameters,
    )
    return ResolvedExecutionConfig(
        test_id=test_case.id,
        provider_id=provider.id,
        provider=provider.provider,
        model=provider.model,
        timeout=timeout,
        max_retries=max_retries,
        flaky=flaky,
        parameters=parameters,
    )
