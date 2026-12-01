"""Length and numeric deterministic assertion evaluators."""

from __future__ import annotations

import math

from promptguard.assertions.base import AssertionResult
from promptguard.config import (
    MaxLengthAssertion,
    MinLengthAssertion,
    NumericEqualsAssertion,
    NumericRangeAssertion,
)


def _parse_strict_float(response_text: str) -> tuple[bool, float | None, str | None]:
    """Parse response_text.strip() strictly as a finite float, rejecting underscores."""
    stripped = response_text.strip()
    if not stripped or "_" in stripped:
        return False, None, f"Response {response_text!r} is not a valid finite number"
    try:
        value = float(stripped)
    except ValueError:
        return False, None, f"Response {response_text!r} is not a valid finite number"
    if not math.isfinite(value):
        return False, None, f"Response {response_text!r} is not a finite number"
    return True, value, None


def evaluate_min_length(config: MinLengthAssertion, response_text: str) -> AssertionResult:
    """Assert minimum character length of the raw response."""
    length = len(response_text)
    passed = length >= config.limit

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.limit,
        actual=length,
        failure_reason=None
        if passed
        else f"Response length {length} is less than minimum {config.limit}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_max_length(config: MaxLengthAssertion, response_text: str) -> AssertionResult:
    """Assert maximum character length of the raw response."""
    length = len(response_text)
    passed = length <= config.limit

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.limit,
        actual=length,
        failure_reason=None
        if passed
        else f"Response length {length} exceeds maximum {config.limit}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_numeric_range(config: NumericRangeAssertion, response_text: str) -> AssertionResult:
    """Assert a numeric response falls within inclusive bounds."""
    expected = (config.min_value, config.max_value)
    ok, value, error_msg = _parse_strict_float(response_text)
    if not ok or value is None:
        return AssertionResult(
            assertion_type=config.type,
            passed=False,
            expected=expected,
            actual=response_text,
            failure_reason=error_msg,
            weight=config.weight,
            critical=config.critical,
            severity=config.severity,
        )

    above_min = config.min_value is None or value >= config.min_value
    below_max = config.max_value is None or value <= config.max_value
    passed = above_min and below_max

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=expected,
        actual=value,
        failure_reason=None
        if passed
        else (
            f"Numeric value {value} is outside inclusive range "
            f"[{config.min_value}, {config.max_value}]"
        ),
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_numeric_equals(config: NumericEqualsAssertion, response_text: str) -> AssertionResult:
    """Assert a numeric response equals a target value within inclusive tolerance."""
    expected = (config.value, config.tolerance)
    ok, value, error_msg = _parse_strict_float(response_text)
    if not ok or value is None:
        return AssertionResult(
            assertion_type=config.type,
            passed=False,
            expected=expected,
            actual=response_text,
            failure_reason=error_msg,
            weight=config.weight,
            critical=config.critical,
            severity=config.severity,
        )

    passed = abs(value - config.value) <= config.tolerance

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=expected,
        actual=value,
        failure_reason=None
        if passed
        else (
            f"Numeric value {value} differs from {config.value} "
            f"by more than tolerance {config.tolerance}"
        ),
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )
