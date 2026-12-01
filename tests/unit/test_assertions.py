"""Unit tests for the deterministic assertion engine (Phase 4)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from promptguard.assertions import (
    AssertionRegistry,
    AssertionResult,
    default_registry,
    evaluate_assertions,
    evaluate_jsonpath,
)
from promptguard.config import JsonPathExistsAssertion, TestCaseConfig
from promptguard.core.models import EvaluationOutcome
from promptguard.exceptions import ConfigurationError
from promptguard.providers.base import NormalizedResponse, TokenUsage


def _make_response(text: str) -> NormalizedResponse:
    return NormalizedResponse(
        text=text,
        provider="openai",
        model="gpt-4o-mini",
        usage=TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        latency_ms=1.0,
        request_id="req-1",
        finish_reason="stop",
    )


def _make_test_case(assertions: list[dict[str, object]]) -> TestCaseConfig:
    return TestCaseConfig.model_validate(
        {
            "id": "tc-1",
            "prompt": "Hello",
            "assertions": assertions,
        }
    )


def test_registry_contains_all_14_builtin_types_and_rejects_unknown() -> None:
    """AC-3: AssertionRegistry dispatches all 14 types and raises ConfigurationError on unknown."""
    expected_types = {
        "exact_match",
        "contains",
        "contains_all",
        "contains_any",
        "contains_none",
        "regex",
        "regex_not",
        "json_schema",
        "json_path_exists",
        "valid_json",
        "min_length",
        "max_length",
        "numeric_range",
        "numeric_equals",
    }
    assert set(default_registry.supported_types()) == expected_types
    for assertion_type in expected_types:
        assert callable(default_registry.get(assertion_type))

    with pytest.raises(ConfigurationError, match="Unknown assertion type"):
        default_registry.get("semantic_similarity")

    custom = AssertionRegistry()
    with pytest.raises(ConfigurationError, match="Unknown assertion type"):
        custom.get("exact_match")


@pytest.mark.parametrize(
    ("assertion_cfg", "passing_text", "failing_text"),
    [
        (
            {"type": "exact_match", "value": "Paris"},
            "Paris",
            "paris",
        ),
        (
            {"type": "exact_match", "value": "Paris", "case_sensitive": False},
            "pArIs",
            "London",
        ),
        (
            {"type": "contains", "value": "hello"},
            "say hello world",
            "say HELLO world",
        ),
        (
            {"type": "contains", "value": "hello", "case_sensitive": False},
            "say HELLO world",
            "goodbye",
        ),
        (
            {"type": "contains_all", "values": ["alpha", "beta"]},
            "alpha and beta",
            "alpha and BETA",
        ),
        (
            {"type": "contains_any", "values": ["cat", "dog"]},
            "a dog barked",
            "a DOG barked",
        ),
        (
            {"type": "contains_none", "values": ["error", "fail"]},
            "ERROR but ok",
            "found error here",
        ),
        (
            {"type": "regex", "pattern": r"^item-\d{2}$"},
            "item-42",
            "ITEM-42",
        ),
        (
            {"type": "regex_not", "pattern": r"secret|token"},
            "public response",
            "leaked token value",
        ),
        (
            {"type": "valid_json"},
            '{"ok": true}',
            "```json\n{\"ok\": true}\n```",
        ),
        (
            {
                "type": "json_schema",
                "schema_def": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {"id": {"type": "integer"}},
                },
            },
            '{"id": 7}',
            '{"id": "seven"}',
        ),
        (
            {"type": "json_path_exists", "path": "$.user.name"},
            '{"user": {"name": "Ada"}}',
            '{"user": {"age": 30}}',
        ),
        (
            {"type": "min_length", "limit": 5},
            "  a  ",
            "abcd",
        ),
        (
            {"type": "max_length", "limit": 4},
            "abcd",
            "  a  ",
        ),
        (
            {"type": "numeric_range", "min_value": 10.0, "max_value": 20.0},
            "10.0",
            "20.1",
        ),
        (
            {"type": "numeric_equals", "value": 3.14, "tolerance": 0.01},
            " 3.15 ",
            "3.20",
        ),
    ],
)
def test_all_14_assertion_types_pass_and_fail_deterministically(
    assertion_cfg: dict[str, object],
    passing_text: str,
    failing_text: str,
) -> None:
    """AC-1, AC-3, AC-4, AC-5: Every assertion type evaluates deterministically."""
    tc = _make_test_case([assertion_cfg])

    pass_outcome = evaluate_assertions(tc, _make_response(passing_text))
    assert pass_outcome.passed is True
    assert pass_outcome.score == pytest.approx(1.0)
    assert pass_outcome.failure_reason is None
    assert len(pass_outcome.assertion_results) == 1
    assert pass_outcome.assertion_results[0].passed is True
    assert pass_outcome.assertion_results[0].failure_reason is None

    fail_outcome = evaluate_assertions(tc, _make_response(failing_text))
    assert fail_outcome.passed is False
    assert fail_outcome.score == pytest.approx(0.0)
    assert fail_outcome.failure_reason is not None
    assert len(fail_outcome.assertion_results) == 1
    assert fail_outcome.assertion_results[0].passed is False
    assert fail_outcome.assertion_results[0].failure_reason is not None


@pytest.mark.parametrize(
    "bad_json",
    [
        "NaN",
        "Infinity",
        "-Infinity",
        '{"value": NaN}',
        '{"value": Infinity}',
        "```json\n{\"ok\": true}\n```",
        "{bad json",
    ],
)
def test_json_assertions_strict_rfc8259_parsing(bad_json: str) -> None:
    """AC-4: JSON assertions reject non-finite constants and markdown-fenced JSON."""
    tc = _make_test_case(
        [
            {"type": "valid_json"},
            {"type": "json_schema", "schema_def": {"type": "object"}},
            {"type": "json_path_exists", "path": "$.value"},
        ]
    )
    outcome = evaluate_assertions(tc, _make_response(bad_json))
    assert outcome.passed is False
    assert len(outcome.assertion_results) == 3
    assert all(not r.passed for r in outcome.assertion_results)


def test_json_schema_reports_first_validation_error_message() -> None:
    """AC-4: json_schema uses validator_for and reports ValidationError.message."""
    tc = _make_test_case(
        [
            {
                "type": "json_schema",
                "schema_def": {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "type": "object",
                    "required": ["count"],
                    "properties": {"count": {"type": "integer"}},
                },
            }
        ]
    )
    outcome = evaluate_assertions(tc, _make_response('{"count": "not-an-int"}'))
    assert outcome.passed is False
    result = outcome.assertion_results[0]
    assert result.failure_reason is not None
    assert "not of type 'integer'" in result.failure_reason


@pytest.mark.parametrize(
    ("path", "payload", "should_pass"),
    [
        ("$", '{"a": 1}', True),
        ("$.empty_str", '{"empty_str": ""}', True),
        ("$.zero", '{"zero": 0}', True),
        ("$.flag", '{"flag": false}', True),
        ("$.nothing", '{"nothing": null}', True),
        ("$.empty_list", '{"empty_list": []}', True),
        ("$['special.key']", '{"special.key": 123}', True),
        ('$["quoted\\"key"]', '{"quoted\\"key": true}', True),
        ("$.items[0]", '{"items": ["first", "second"]}', True),
        ("$.items[-1]", '{"items": ["first", "second"]}', True),
        ("$.items[5]", '{"items": ["first", "second"]}', False),
        ("$.items[*].id", '{"items": [{"id": 1}, {"id": 2}]}', True),
        ("$.items[*].missing", '{"items": [{"id": 1}, {"id": 2}]}', False),
        ("$.meta.*", '{"meta": {"k": "v"}}', True),
        ("$..target", '{"a": {"b": [{"target": 0}]}}', True),
        ("$..['target']", '{"a": {"b": [{"target": null}]}}', True),
        ("$..[0]", '{"a": {"b": ["hit"]}}', True),
        ("$..*", '{"a": {"b": 1}}', True),
        ("$..absent", '{"a": {"b": 1}}', False),
    ],
)
def test_jsonpath_traversal_and_falsy_values(
    path: str,
    payload: str,
    should_pass: bool,
) -> None:
    """AC-4: json_path_exists supports full traversal grammar and falsy values."""
    tc = _make_test_case([{"type": "json_path_exists", "path": path}])
    outcome = evaluate_assertions(tc, _make_response(payload))
    assert outcome.passed is should_pass


@pytest.mark.parametrize(
    "unsupported_path",
    [
        "$[0:2]",
        "$[:]",
        "$[0,1]",
        "$['a','b']",
        "$[foo]",
        "$[?(@.a == 1)]",
        "$.items[]",
    ],
)
def test_config_rejects_unsupported_jsonpath_bracket_syntax(unsupported_path: str) -> None:
    """AC-4: _consume_bracket_segment rejects slices, unions, unquoted keys, and filters."""
    with pytest.raises(ValidationError):
        JsonPathExistsAssertion(type="json_path_exists", path=unsupported_path)

    with pytest.raises(ConfigurationError):
        evaluate_jsonpath({"a": 1}, unsupported_path)


def test_jsonpath_recursive_descent_handles_deeply_nested_json() -> None:
    """_iter_descendants traverses 1600+ nested levels without hitting RecursionError."""
    depth = 1600
    payload_obj: dict[str, object] = {"target": "found"}
    for _ in range(depth):
        payload_obj = {"nested": payload_obj}

    matches = evaluate_jsonpath(payload_obj, "$..target")
    assert matches == ["found"]

    # Also test deeply nested lists via json.loads (1600+ levels accepted by C json parser).
    deep_json = "[" * depth + '{"target": 42}' + "]" * depth
    tc = _make_test_case([{"type": "json_path_exists", "path": "$..target"}])
    outcome = evaluate_assertions(tc, _make_response(deep_json))
    assert outcome.passed is True


@pytest.mark.parametrize(
    "bad_number",
    [
        "The answer is 42",
        "1_000",
        "NaN",
        "nan",
        "inf",
        "+inf",
        "-inf",
        "Infinity",
        "",
        "   ",
    ],
)
def test_numeric_assertions_reject_nonfinite_and_underscored_values(bad_number: str) -> None:
    """AC-5: numeric_range and numeric_equals reject prose, underscores, NaN, and infinities."""
    tc = _make_test_case(
        [
            {"type": "numeric_range", "min_value": 0.0, "max_value": 100.0},
            {"type": "numeric_equals", "value": 42.0, "tolerance": 1.0},
        ]
    )
    outcome = evaluate_assertions(tc, _make_response(bad_number))
    assert outcome.passed is False
    assert len(outcome.assertion_results) == 2
    assert all(not r.passed for r in outcome.assertion_results)
    assert all(r.actual == bad_number for r in outcome.assertion_results)


def test_numeric_one_sided_range_and_inclusive_bounds() -> None:
    """AC-5: One-sided numeric_range bounds and inclusive equality work."""
    tc = _make_test_case(
        [
            {"type": "numeric_range", "min_value": 5.0},
            {"type": "numeric_range", "max_value": 10.0},
            {"type": "numeric_equals", "value": 5.0, "tolerance": 0.0},
        ]
    )
    outcome = evaluate_assertions(tc, _make_response("  5.0  "))
    assert outcome.passed is True
    assert all(r.actual == 5.0 for r in outcome.assertion_results)


def test_weighted_scoring_severity_critical_and_no_short_circuit() -> None:
    """AC-1, AC-2, AC-6: Weighted scoring, warning/info non-blocking, critical override."""
    # Warning/info failure lowers score but keeps passed=True when error/critical pass
    tc_warn = _make_test_case(
        [
            {"type": "exact_match", "value": "ok", "weight": 3.0, "severity": "error"},
            {"type": "contains", "value": "missing", "weight": 1.0, "severity": "warning"},
            {"type": "min_length", "limit": 100, "weight": 1.0, "severity": "info"},
        ]
    )
    outcome_warn = evaluate_assertions(tc_warn, _make_response("ok"))
    assert outcome_warn.passed is True
    assert outcome_warn.score == pytest.approx(3.0 / 5.0)
    assert outcome_warn.failure_reason is None
    assert len(outcome_warn.assertion_results) == 3
    assert [r.passed for r in outcome_warn.assertion_results] == [True, False, False]

    # Critical=True fails the test even with severity="info" and weight=0.0
    tc_crit = _make_test_case(
        [
            {"type": "exact_match", "value": "ok", "weight": 5.0, "severity": "error"},
            {
                "type": "contains",
                "value": "must-have",
                "weight": 0.0,
                "severity": "info",
                "critical": True,
            },
        ]
    )
    outcome_crit = evaluate_assertions(tc_crit, _make_response("ok"))
    assert outcome_crit.passed is False
    assert outcome_crit.score == pytest.approx(1.0)
    assert outcome_crit.failure_reason is not None
    assert "must-have" in outcome_crit.failure_reason


def test_zero_total_weight_and_empty_assertions_edge_cases() -> None:
    """AC-2, AC-6: Zero total weight returns 1.0 if all pass else 0.0; empty assertions pass."""
    tc_zero_pass = _make_test_case(
        [{"type": "exact_match", "value": "yes", "weight": 0.0}]
    )
    assert evaluate_assertions(tc_zero_pass, _make_response("yes")).score == pytest.approx(1.0)

    tc_zero_fail = _make_test_case(
        [
            {"type": "exact_match", "value": "yes", "weight": 0.0},
            {"type": "contains", "value": "missing", "weight": 0.0, "severity": "warning"},
        ]
    )
    zero_fail_outcome = evaluate_assertions(tc_zero_fail, _make_response("yes"))
    assert zero_fail_outcome.passed is True
    assert zero_fail_outcome.score == pytest.approx(0.0)

    empty_tc = TestCaseConfig.model_construct(id="empty", prompt="hi", assertions=[])
    empty_outcome = evaluate_assertions(empty_tc, _make_response("anything"))
    assert empty_outcome == EvaluationOutcome(
        passed=True,
        score=1.0,
        failure_reason=None,
        assertion_results=(),
    )

    sample_result = AssertionResult(
        assertion_type="exact_match",
        passed=True,
        expected="a",
        actual="a",
    )
    assert sample_result.weight == 1.0
    assert sample_result.critical is False
    assert sample_result.severity == "error"


def test_evaluate_assertions_uses_custom_registry_and_propagates_unknown_error() -> None:
    """AC-3: evaluate_assertions dispatches through an explicit AssertionRegistry."""
    custom_registry = AssertionRegistry()
    custom_registry.register(
        "exact_match",
        lambda cfg, text: AssertionResult(
            assertion_type=cfg.type,
            passed=(text == "custom-ok"),
            expected="custom-ok",
            actual=text,
            failure_reason=None if text == "custom-ok" else "custom mismatch",
            weight=cfg.weight,
            critical=cfg.critical,
            severity=cfg.severity,
        ),
    )

    tc_exact = _make_test_case([{"type": "exact_match", "value": "ignored"}])
    outcome = evaluate_assertions(tc_exact, _make_response("custom-ok"), registry=custom_registry)
    assert outcome.passed is True
    assert outcome.assertion_results[0].expected == "custom-ok"

    tc_missing = _make_test_case([{"type": "valid_json"}])
    with pytest.raises(ConfigurationError, match="Unknown assertion type"):
        evaluate_assertions(tc_missing, _make_response("{}"), registry=custom_registry)


def test_evaluate_assertions_joins_only_blocking_failure_reasons_and_blocks_zero_weight_error() -> (
    None
):
    """AC-2, AC-6: Blocking error/critical reasons join with '; '; warning/info are excluded."""
    tc = _make_test_case(
        [
            {"type": "exact_match", "value": "expected", "weight": 0.0, "severity": "error"},
            {
                "type": "contains",
                "value": "must",
                "weight": 1.0,
                "severity": "info",
                "critical": True,
            },
            {"type": "min_length", "limit": 999, "weight": 1.0, "severity": "warning"},
        ]
    )
    outcome = evaluate_assertions(tc, _make_response("actual"))
    assert outcome.passed is False
    assert outcome.score == pytest.approx(0.0)
    assert outcome.failure_reason is not None
    assert "did not exactly match" in outcome.failure_reason
    assert "did not contain expected substring 'must'" in outcome.failure_reason
    assert "; " in outcome.failure_reason
    assert "less than minimum 999" not in outcome.failure_reason

