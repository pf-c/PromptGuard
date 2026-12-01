"""String matching deterministic assertion evaluators."""

from __future__ import annotations

from promptguard.assertions.base import AssertionResult
from promptguard.config import (
    ContainsAllAssertion,
    ContainsAnyAssertion,
    ContainsAssertion,
    ContainsNoneAssertion,
    ExactMatchAssertion,
)


def evaluate_exact_match(config: ExactMatchAssertion, response_text: str) -> AssertionResult:
    """Assert exact string equality with the model response."""
    if config.case_sensitive:
        passed = response_text == config.value
    else:
        passed = response_text.casefold() == config.value.casefold()

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.value,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response did not exactly match expected value {config.value!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_contains(config: ContainsAssertion, response_text: str) -> AssertionResult:
    """Assert the response contains the expected substring."""
    if config.case_sensitive:
        passed = config.value in response_text
    else:
        passed = config.value.casefold() in response_text.casefold()

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.value,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response did not contain expected substring {config.value!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_contains_all(config: ContainsAllAssertion, response_text: str) -> AssertionResult:
    """Assert the response contains all listed substrings (case-sensitive)."""
    missing = [value for value in config.values if value not in response_text]
    passed = len(missing) == 0

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.values,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response missing required substrings: {missing!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_contains_any(config: ContainsAnyAssertion, response_text: str) -> AssertionResult:
    """Assert the response contains at least one listed substring (case-sensitive)."""
    passed = any(value in response_text for value in config.values)

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.values,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response contained none of the expected substrings: {config.values!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_contains_none(config: ContainsNoneAssertion, response_text: str) -> AssertionResult:
    """Assert the response contains none of the listed substrings (case-sensitive)."""
    found = [value for value in config.values if value in response_text]
    passed = len(found) == 0

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.values,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response contained forbidden substrings: {found!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )
