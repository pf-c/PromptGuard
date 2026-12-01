"""Core orchestration and shared models."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from promptguard.core.context import AssertionEvaluator, ExecutionContext, default_evaluator
    from promptguard.core.executor import TestExecutor
    from promptguard.core.loader import load_suite, load_yaml_file
    from promptguard.core.models import (
        DEFAULT_MAX_RETRIES,
        DEFAULT_TIMEOUT_SECONDS,
        PROVIDER_CAPABILITIES,
        AttemptRecord,
        EvaluationOutcome,
        ExecutionStatus,
        ExitCode,
        ProviderCapabilities,
        ResolvedExecutionConfig,
        SuiteExecutionResult,
        SuiteLoadResult,
        TestExecutionResult,
        resolve_execution_config,
    )
    from promptguard.core.runner import DEFAULT_GLOBAL_CONCURRENCY, SuiteRunner
    from promptguard.core.scheduler import ScheduledWorkItem, TestScheduler, schedule_suite

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AssertionEvaluator": ("promptguard.core.context", "AssertionEvaluator"),
    "ExecutionContext": ("promptguard.core.context", "ExecutionContext"),
    "default_evaluator": ("promptguard.core.context", "default_evaluator"),
    "TestExecutor": ("promptguard.core.executor", "TestExecutor"),
    "load_suite": ("promptguard.core.loader", "load_suite"),
    "load_yaml_file": ("promptguard.core.loader", "load_yaml_file"),
    "DEFAULT_MAX_RETRIES": ("promptguard.core.models", "DEFAULT_MAX_RETRIES"),
    "DEFAULT_TIMEOUT_SECONDS": ("promptguard.core.models", "DEFAULT_TIMEOUT_SECONDS"),
    "PROVIDER_CAPABILITIES": ("promptguard.core.models", "PROVIDER_CAPABILITIES"),
    "AttemptRecord": ("promptguard.core.models", "AttemptRecord"),
    "EvaluationOutcome": ("promptguard.core.models", "EvaluationOutcome"),
    "ExecutionStatus": ("promptguard.core.models", "ExecutionStatus"),
    "ExitCode": ("promptguard.core.models", "ExitCode"),
    "ProviderCapabilities": ("promptguard.core.models", "ProviderCapabilities"),
    "ResolvedExecutionConfig": ("promptguard.core.models", "ResolvedExecutionConfig"),
    "SuiteExecutionResult": ("promptguard.core.models", "SuiteExecutionResult"),
    "SuiteLoadResult": ("promptguard.core.models", "SuiteLoadResult"),
    "TestExecutionResult": ("promptguard.core.models", "TestExecutionResult"),
    "resolve_execution_config": ("promptguard.core.models", "resolve_execution_config"),
    "DEFAULT_GLOBAL_CONCURRENCY": ("promptguard.core.runner", "DEFAULT_GLOBAL_CONCURRENCY"),
    "SuiteRunner": ("promptguard.core.runner", "SuiteRunner"),
    "ScheduledWorkItem": ("promptguard.core.scheduler", "ScheduledWorkItem"),
    "TestScheduler": ("promptguard.core.scheduler", "TestScheduler"),
    "schedule_suite": ("promptguard.core.scheduler", "schedule_suite"),
}

__all__ = [
    "DEFAULT_GLOBAL_CONCURRENCY",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_TIMEOUT_SECONDS",
    "PROVIDER_CAPABILITIES",
    "AssertionEvaluator",
    "AttemptRecord",
    "EvaluationOutcome",
    "ExecutionContext",
    "ExecutionStatus",
    "ExitCode",
    "ProviderCapabilities",
    "ResolvedExecutionConfig",
    "ScheduledWorkItem",
    "SuiteExecutionResult",
    "SuiteLoadResult",
    "SuiteRunner",
    "TestExecutionResult",
    "TestExecutor",
    "TestScheduler",
    "default_evaluator",
    "load_suite",
    "load_yaml_file",
    "resolve_execution_config",
    "schedule_suite",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
