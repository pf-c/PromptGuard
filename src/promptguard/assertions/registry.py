"""Assertion registration and lookup."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from promptguard.assertions.base import AssertionEvaluatorFn, AssertionResult
from promptguard.assertions.exact import (
    evaluate_contains,
    evaluate_contains_all,
    evaluate_contains_any,
    evaluate_contains_none,
    evaluate_exact_match,
)
from promptguard.assertions.json_schema import (
    evaluate_json_path_exists,
    evaluate_json_schema,
    evaluate_valid_json,
)
from promptguard.assertions.regex import evaluate_regex, evaluate_regex_not
from promptguard.assertions.rules import (
    evaluate_max_length,
    evaluate_min_length,
    evaluate_numeric_equals,
    evaluate_numeric_range,
)
from promptguard.exceptions import ConfigurationError


class AssertionRegistry:
    """Registry mapping assertion type identifiers to deterministic evaluator functions."""

    def __init__(self) -> None:
        self._evaluators: dict[str, AssertionEvaluatorFn] = {}

    def register(self, assertion_type: str, fn: Callable[[Any, str], AssertionResult]) -> None:
        """Register an evaluator function for an assertion type."""
        self._evaluators[assertion_type] = fn

    def get(self, assertion_type: str) -> AssertionEvaluatorFn:
        """Return the evaluator for assertion_type or raise ConfigurationError."""
        evaluator = self._evaluators.get(assertion_type)
        if evaluator is None:
            raise ConfigurationError(f"Unknown assertion type: {assertion_type!r}")
        return evaluator

    def supported_types(self) -> tuple[str, ...]:
        """Return all registered assertion type names."""
        return tuple(self._evaluators.keys())


def build_default_registry() -> AssertionRegistry:
    """Create and populate an AssertionRegistry with all 14 built-in evaluators."""
    registry = AssertionRegistry()
    registry.register("exact_match", evaluate_exact_match)
    registry.register("contains", evaluate_contains)
    registry.register("contains_all", evaluate_contains_all)
    registry.register("contains_any", evaluate_contains_any)
    registry.register("contains_none", evaluate_contains_none)
    registry.register("regex", evaluate_regex)
    registry.register("regex_not", evaluate_regex_not)
    registry.register("json_schema", evaluate_json_schema)
    registry.register("json_path_exists", evaluate_json_path_exists)
    registry.register("valid_json", evaluate_valid_json)
    registry.register("min_length", evaluate_min_length)
    registry.register("max_length", evaluate_max_length)
    registry.register("numeric_range", evaluate_numeric_range)
    registry.register("numeric_equals", evaluate_numeric_equals)
    return registry


default_registry = build_default_registry()
