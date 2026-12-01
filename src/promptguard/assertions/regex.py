"""Regular expression deterministic assertion evaluators."""

from __future__ import annotations

import re

from promptguard.assertions.base import AssertionResult
from promptguard.config import RegexAssertion, RegexNotAssertion


def evaluate_regex(config: RegexAssertion, response_text: str) -> AssertionResult:
    """Assert the response matches the configured regular expression."""
    passed = re.search(config.pattern, response_text) is not None

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.pattern,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response did not match regex pattern {config.pattern!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_regex_not(config: RegexNotAssertion, response_text: str) -> AssertionResult:
    """Assert the response does not match the configured regular expression."""
    passed = re.search(config.pattern, response_text) is None

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.pattern,
        actual=response_text,
        failure_reason=None
        if passed
        else f"Response matched forbidden regex pattern {config.pattern!r}",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )
