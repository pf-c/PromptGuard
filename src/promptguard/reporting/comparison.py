"""Deterministic regression comparison between two PromptGuard runs."""

from __future__ import annotations

from dataclasses import dataclass

from promptguard.storage.repository import RunRecord

type TestKey = tuple[str, str]

_PASSING_STATUSES = frozenset({"PASS", "FLAKY"})
_FAILING_STATUSES = frozenset({"FAIL", "ERROR", "SKIPPED"})
_RECOVERABLE_STATUSES = frozenset({"FAIL", "ERROR"})


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    """Deterministic diff and regression assessment between current and baseline runs."""

    current_run_id: str
    baseline_run_id: str
    compatible: bool
    incompatibility_reason: str | None
    pass_rate_delta: float
    average_score_delta: float
    latency_delta_ms: float
    input_tokens_delta: int
    output_tokens_delta: int
    flaky_rate_delta: float
    new_failures: tuple[TestKey, ...]
    recovered_tests: tuple[TestKey, ...]
    added_tests: tuple[TestKey, ...]
    removed_tests: tuple[TestKey, ...]
    regression_detected: bool
    score_drop_threshold: float


def _flaky_rate(run: RunRecord) -> float:
    if run.total_tests <= 0:
        return 0.0
    return run.flaky_count / run.total_tests


def compare_runs(
    current: RunRecord,
    baseline: RunRecord,
    *,
    score_drop_threshold: float = 0.05,
) -> ComparisonResult:
    """Compare a current RunRecord against a baseline RunRecord deterministically."""
    if score_drop_threshold < 0.0:
        raise ValueError(f"score_drop_threshold must be >= 0.0, got {score_drop_threshold}")

    compatible = True
    incompatibility_reason: str | None = None
    if current.suite_name != baseline.suite_name:
        compatible = False
        incompatibility_reason = (
            f"Suite name mismatch: current {current.suite_name!r} != "
            f"baseline {baseline.suite_name!r}"
        )
    elif current.suite_signature != baseline.suite_signature:
        compatible = False
        incompatibility_reason = (
            "Suite signature mismatch: test cases or provider/model targets differ"
        )

    current_map = {(tr.test_id, tr.provider_id): tr for tr in current.test_results}
    baseline_map = {(tr.test_id, tr.provider_id): tr for tr in baseline.test_results}

    common_keys = sorted(current_map.keys() & baseline_map.keys())
    new_failures: list[TestKey] = []
    recovered_tests: list[TestKey] = []

    for key in common_keys:
        base_status = baseline_map[key].status
        curr_status = current_map[key].status
        if base_status in _PASSING_STATUSES and curr_status in _FAILING_STATUSES:
            new_failures.append(key)
        elif base_status in _RECOVERABLE_STATUSES and curr_status in _PASSING_STATUSES:
            recovered_tests.append(key)

    added_tests = tuple(sorted(current_map.keys() - baseline_map.keys()))
    removed_tests = tuple(sorted(baseline_map.keys() - current_map.keys()))

    pass_rate_delta = current.pass_rate - baseline.pass_rate
    average_score_delta = current.average_score - baseline.average_score
    latency_delta_ms = current.duration_ms - baseline.duration_ms
    input_tokens_delta = current.total_input_tokens - baseline.total_input_tokens
    output_tokens_delta = current.total_output_tokens - baseline.total_output_tokens
    flaky_rate_delta = _flaky_rate(current) - _flaky_rate(baseline)

    regression_detected = len(new_failures) > 0 or average_score_delta < -score_drop_threshold

    return ComparisonResult(
        current_run_id=current.id,
        baseline_run_id=baseline.id,
        compatible=compatible,
        incompatibility_reason=incompatibility_reason,
        pass_rate_delta=pass_rate_delta,
        average_score_delta=average_score_delta,
        latency_delta_ms=latency_delta_ms,
        input_tokens_delta=input_tokens_delta,
        output_tokens_delta=output_tokens_delta,
        flaky_rate_delta=flaky_rate_delta,
        new_failures=tuple(new_failures),
        recovered_tests=tuple(recovered_tests),
        added_tests=added_tests,
        removed_tests=removed_tests,
        regression_detected=regression_detected,
        score_drop_threshold=score_drop_threshold,
    )
