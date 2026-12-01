"""Deterministic JSON report renderer for PromptGuard runs."""

from __future__ import annotations

import json
from typing import Any

from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import (
    REDACTED_FAILURE_REASON,
    AttemptRecord,
    RunRecord,
    TestResultRecord,
)


def _serialize_attempt(attempt: AttemptRecord, *, store_responses: bool) -> dict[str, Any]:
    failure_reason = attempt.failure_reason
    if not store_responses and failure_reason is not None:
        failure_reason = REDACTED_FAILURE_REASON

    return {
        "attempt_number": attempt.attempt_number,
        "api_attempts": attempt.api_attempts,
        "status": attempt.status,
        "passed": attempt.passed,
        "score": attempt.score,
        "failure_reason": failure_reason,
        "error_type": attempt.error_type,
        "error_message": attempt.error_message,
        "duration_ms": attempt.duration_ms,
        "input_tokens": attempt.input_tokens,
        "output_tokens": attempt.output_tokens,
        "request_id": attempt.request_id,
        "finish_reason": attempt.finish_reason,
        "latency_ms": attempt.latency_ms,
        "response_text": attempt.response_text if store_responses else None,
        "assertion_results": [
            {
                "assertion_type": ar.assertion_type,
                "passed": ar.passed,
                "expected": ar.expected,
                "actual": ar.actual if store_responses else None,
                "failure_reason": (
                    ar.failure_reason
                    if store_responses or ar.failure_reason is None
                    else REDACTED_FAILURE_REASON
                ),
                "weight": ar.weight,
                "critical": ar.critical,
                "severity": ar.severity,
            }
            for ar in attempt.assertion_results
        ],
    }


def _serialize_test_result(
    result: TestResultRecord,
    *,
    store_responses: bool,
) -> dict[str, Any]:
    return {
        "test_id": result.test_id,
        "provider_id": result.provider_id,
        "provider": result.provider,
        "model": result.model,
        "status": result.status,
        "score": result.score,
        "duration_ms": result.duration_ms,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "final_response_text": result.final_response_text if store_responses else None,
        "response_sha256": result.response_sha256,
        "response_length": result.response_length,
        "attempts": [
            _serialize_attempt(attempt, store_responses=store_responses)
            for attempt in result.attempts
        ],
    }


def _serialize_comparison(comparison: ComparisonResult) -> dict[str, Any]:
    return {
        "current_run_id": comparison.current_run_id,
        "baseline_run_id": comparison.baseline_run_id,
        "compatible": comparison.compatible,
        "incompatibility_reason": comparison.incompatibility_reason,
        "pass_rate_delta": comparison.pass_rate_delta,
        "average_score_delta": comparison.average_score_delta,
        "latency_delta_ms": comparison.latency_delta_ms,
        "input_tokens_delta": comparison.input_tokens_delta,
        "output_tokens_delta": comparison.output_tokens_delta,
        "flaky_rate_delta": comparison.flaky_rate_delta,
        "new_failures": [list(item) for item in comparison.new_failures],
        "recovered_tests": [list(item) for item in comparison.recovered_tests],
        "added_tests": [list(item) for item in comparison.added_tests],
        "removed_tests": [list(item) for item in comparison.removed_tests],
        "regression_detected": comparison.regression_detected,
        "score_drop_threshold": comparison.score_drop_threshold,
    }


def render_json_report(
    run: RunRecord,
    comparison: ComparisonResult | None = None,
) -> str:
    """Render a deterministic, byte-identical JSON report string for a RunRecord."""
    store_responses = run.store_responses
    sorted_results = sorted(run.test_results, key=lambda r: (r.test_id, r.provider_id))

    payload: dict[str, Any] = {
        "schema_version": 1,
        "run": {
            "id": run.id,
            "suite_name": run.suite_name,
            "suite_hash": run.suite_hash,
            "suite_signature": run.suite_signature,
            "started_at": run.started_at.isoformat(),
            "finished_at": run.finished_at.isoformat(),
            "duration_ms": run.duration_ms,
            "aborted": run.aborted,
            "pass_rate": run.pass_rate,
            "average_score": run.average_score,
            "total_tests": run.total_tests,
            "passed_count": run.passed_count,
            "failed_count": run.failed_count,
            "flaky_count": run.flaky_count,
            "error_count": run.error_count,
            "skipped_count": run.skipped_count,
            "total_input_tokens": run.total_input_tokens,
            "total_output_tokens": run.total_output_tokens,
            "baseline_run_id": run.baseline_run_id,
            "git_commit": run.git_commit,
            "git_branch": run.git_branch,
            "store_responses": run.store_responses,
        },
        "comparison": _serialize_comparison(comparison) if comparison is not None else None,
        "test_results": [
            _serialize_test_result(item, store_responses=store_responses)
            for item in sorted_results
        ],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"
