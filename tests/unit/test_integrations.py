"""Unit tests for CI environment detection, summary formatting, emitters, and templates."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import yaml

from promptguard.exceptions import ConfigurationError
from promptguard.integrations import (
    CIEnvironment,
    detect_ci_environment,
    emit_github_integration,
    emit_gitlab_integration,
    escape_markdown_cell,
    escape_workflow_message,
    escape_workflow_property,
    format_markdown_summary,
)
from promptguard.integrations.base import extract_test_failure_detail
from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import (
    REDACTED_FAILURE_REASON,
    AssertionResultRecord,
    AttemptRecord,
    RunRecord,
    TestResultRecord,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_run_record(
    *,
    test_results: tuple[TestResultRecord, ...] = (),
    passed_count: int = 1,
    failed_count: int = 0,
    flaky_count: int = 0,
    error_count: int = 0,
    skipped_count: int = 0,
    aborted: bool = False,
    store_responses: bool = False,
) -> RunRecord:
    now = datetime(2026, 12, 2, 0, 0, 0, tzinfo=UTC)
    total = passed_count + failed_count + flaky_count + error_count + skipped_count
    pass_rate = (passed_count + flaky_count) / total if total > 0 else 0.0
    return RunRecord(
        id="run-123",
        suite_name="ci-test-suite",
        suite_hash="hash-1",
        suite_signature="sig-1",
        started_at=now,
        finished_at=now,
        duration_ms=125.0,
        aborted=aborted,
        pass_rate=pass_rate,
        average_score=0.75,
        total_tests=total,
        passed_count=passed_count,
        failed_count=failed_count,
        flaky_count=flaky_count,
        error_count=error_count,
        skipped_count=skipped_count,
        total_input_tokens=100,
        total_output_tokens=50,
        baseline_run_id="run-000",
        git_commit="abc1234",
        git_branch="main",
        store_responses=store_responses,
        test_results=test_results,
    )


def test_detect_ci_environment_none_and_invalid() -> None:
    assert detect_ci_environment("auto", {}) is None
    assert detect_ci_environment("none", {"GITHUB_ACTIONS": "true"}) is None

    try:
        detect_ci_environment("bitbucket", {})  # type: ignore[arg-type]
    except ConfigurationError as exc:
        assert "Invalid CI mode" in str(exc)
    else:
        raise AssertionError("Expected ConfigurationError for invalid CI mode")


def test_detect_ci_environment_github_and_empty_normalization(tmp_path: Path) -> None:
    summary_file = tmp_path / "summary.md"
    env = detect_ci_environment(
        "auto",
        {
            "GITHUB_ACTIONS": "true",
            "GITLAB_CI": "true",
            "GITHUB_SHA": "deadbeef",
            "GITHUB_HEAD_REF": "feat/ci",
            "GITHUB_REF_NAME": "refs/pull/42/merge",
            "GITHUB_REF": "refs/pull/42/merge",
            "GITHUB_SERVER_URL": "https://github.com/",
            "GITHUB_REPOSITORY": "acme/promptguard",
            "GITHUB_RUN_ID": "98765",
            "GITHUB_STEP_SUMMARY": str(summary_file),
        },
    )
    assert env == CIEnvironment(
        provider="github",
        commit_sha="deadbeef",
        branch="feat/ci",
        pr_or_mr_id="42",
        run_url="https://github.com/acme/promptguard/actions/runs/98765",
        summary_path=summary_file,
    )

    empty_env = detect_ci_environment(
        "github",
        {
            "GITHUB_SHA": "",
            "GITHUB_HEAD_REF": "   ",
            "GITHUB_REF_NAME": "main",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_REPOSITORY": "acme/promptguard",
            "GITHUB_RUN_ID": "",
            "GITHUB_STEP_SUMMARY": "",
        },
    )
    assert empty_env is not None
    assert empty_env.commit_sha is None
    assert empty_env.branch == "main"
    assert empty_env.run_url is None
    assert empty_env.summary_path is None


def test_detect_ci_environment_gitlab() -> None:
    env = detect_ci_environment(
        "auto",
        {
            "GITLAB_CI": "true",
            "CI_COMMIT_SHA": "cafebabe",
            "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME": "",
            "CI_COMMIT_BRANCH": "feature-x",
            "CI_MERGE_REQUEST_IID": "17",
            "CI_JOB_URL": "https://gitlab.example.com/jobs/17",
        },
    )
    assert env == CIEnvironment(
        provider="gitlab",
        commit_sha="cafebabe",
        branch="feature-x",
        pr_or_mr_id="17",
        run_url="https://gitlab.example.com/jobs/17",
        summary_path=None,
    )


def test_escape_helpers() -> None:
    assert escape_markdown_cell("a|b<script>\r\nc\nd") == "a\\|b&lt;script&gt;<br>c<br>d"
    assert escape_workflow_message("50% done\r\nnext") == "50%25 done%0D%0Anext"
    assert escape_workflow_property("FAIL: a, b\n100%") == "FAIL%3A a%2C b%0A100%25"


def test_format_markdown_summary_determinism_sorting_and_redaction() -> None:
    tr_b = TestResultRecord(
        test_id="z-test",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="PASS",
        score=1.0,
        duration_ms=20.0,
        input_tokens=10,
        output_tokens=5,
        final_response_text="secret-pass-output",
        response_sha256="sha-b",
        response_length=18,
        attempts=(),
    )
    tr_a = TestResultRecord(
        test_id="a-test|1<tag>",
        provider_id="p2",
        provider="openai",
        model="gpt-4o-mini",
        status="FAIL",
        score=0.0,
        duration_ms=30.0,
        input_tokens=12,
        output_tokens=6,
        final_response_text="SECRET_RAW_RESPONSE",
        response_sha256="sha-a",
        response_length=19,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason="Actual output contained SECRET_RAW_RESPONSE",
                error_type=None,
                error_message=None,
                duration_ms=30.0,
                input_tokens=12,
                output_tokens=6,
                request_id="req-1",
                finish_reason="stop",
                latency_ms=30.0,
                response_text="SECRET_RAW_RESPONSE",
                assertion_results=(
                    AssertionResultRecord(
                        assertion_type="contains",
                        passed=False,
                        expected="hello",
                        actual="SECRET_RAW_RESPONSE",
                        failure_reason="SECRET_RAW_RESPONSE",
                        weight=1.0,
                        critical=False,
                        severity="error",
                    ),
                ),
            ),
        ),
    )

    comparison = ComparisonResult(
        current_run_id="run-123",
        baseline_run_id="run-000",
        compatible=False,
        incompatibility_reason="Suite signature mismatch",
        pass_rate_delta=-0.5,
        average_score_delta=-0.25,
        latency_delta_ms=15.0,
        input_tokens_delta=10,
        output_tokens_delta=5,
        flaky_rate_delta=0.1,
        new_failures=(("a-test|1<tag>", "p2"),),
        recovered_tests=(),
        added_tests=(),
        removed_tests=(),
        regression_detected=True,
        score_drop_threshold=0.05,
    )

    run_redacted = _make_run_record(
        test_results=(tr_b, tr_a),
        passed_count=1,
        failed_count=1,
        store_responses=False,
    )
    summary1 = format_markdown_summary(run_redacted, comparison=comparison)
    summary2 = format_markdown_summary(run_redacted, comparison=comparison)
    assert summary1 == summary2
    assert "## PromptGuard Summary: FAIL" in summary1
    assert "SECRET_RAW_RESPONSE" not in summary1
    assert REDACTED_FAILURE_REASON in summary1
    assert "a-test\\|1&lt;tag&gt;" in summary1
    assert "Suite signature mismatch" in summary1
    assert "Pass Rate Delta" in summary1
    assert summary1.index("a-test\\|1&lt;tag&gt;") < summary1.index("z-test")

    run_unredacted = _make_run_record(
        test_results=(tr_a,),
        passed_count=0,
        failed_count=1,
        store_responses=True,
    )
    summary_unredacted = format_markdown_summary(run_unredacted)
    assert "Actual output contained SECRET_RAW_RESPONSE" in summary_unredacted


def test_format_markdown_summary_strict_flaky_header() -> None:
    run = _make_run_record(passed_count=0, flaky_count=1)
    assert "## PromptGuard Summary: PASS" in format_markdown_summary(run, strict_flaky=False)
    assert "## PromptGuard Summary: FAIL" in format_markdown_summary(run, strict_flaky=True)


def test_emit_github_integration_annotations_and_warnings(tmp_path: Path) -> None:
    flaky_tr = TestResultRecord(
        test_id="flaky-1",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="FLAKY",
        score=0.5,
        duration_ms=10.0,
        input_tokens=5,
        output_tokens=2,
        final_response_text=None,
        response_sha256=None,
        response_length=None,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason="line1\nline2 100%",
                error_type=None,
                error_message=None,
                duration_ms=5.0,
                input_tokens=5,
                output_tokens=2,
                request_id=None,
                finish_reason=None,
                latency_ms=5.0,
                response_text=None,
            ),
        ),
    )
    run = _make_run_record(
        test_results=(flaky_tr,),
        passed_count=0,
        flaky_count=1,
        aborted=True,
        store_responses=True,
    )
    comparison = ComparisonResult(
        current_run_id="run-123",
        baseline_run_id="run-000",
        compatible=True,
        incompatibility_reason=None,
        pass_rate_delta=0.0,
        average_score_delta=-0.2,
        latency_delta_ms=0.0,
        input_tokens_delta=0,
        output_tokens_delta=0,
        flaky_rate_delta=0.0,
        new_failures=(),
        recovered_tests=(),
        added_tests=(),
        removed_tests=(),
        regression_detected=True,
        score_drop_threshold=0.05,
    )

    summary_file = tmp_path / "step-summary.md"
    env = CIEnvironment(
        provider="github",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id=None,
        run_url=None,
        summary_path=summary_file,
    )
    buf = io.StringIO()
    warnings = emit_github_integration(run, comparison, env, strict_flaky=False, stream=buf)
    assert warnings == []
    output = buf.getvalue()
    assert "::warning title=FLAKY%3A flaky-1 (p1)::line1%0Aline2 100%25" in output
    assert "::error title=Run Aborted%3A ci-test-suite::" in output
    assert "::error title=Regression Detected%3A ci-test-suite::" in output
    assert summary_file.exists()

    buf_strict = io.StringIO()
    env_no_summary = CIEnvironment(
        provider="github",
        commit_sha=None,
        branch=None,
        pr_or_mr_id=None,
        run_url=None,
        summary_path=None,
    )
    warnings_no_summary = emit_github_integration(
        run, None, env_no_summary, strict_flaky=True, stream=buf_strict
    )
    assert len(warnings_no_summary) == 1
    assert "GITHUB_STEP_SUMMARY" in warnings_no_summary[0]
    assert "::error title=FLAKY%3A flaky-1 (p1)::" in buf_strict.getvalue()


def test_emit_gitlab_integration_write_and_oserror(tmp_path: Path) -> None:
    run = _make_run_record()
    env = CIEnvironment(
        provider="gitlab",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id="9",
        run_url=None,
        summary_path=None,
    )
    out_file = tmp_path / "nested" / "ci-summary.md"
    warnings = emit_gitlab_integration(run, None, env, out_file)
    assert warnings == []
    assert "## PromptGuard Summary: PASS" in out_file.read_text(encoding="utf-8")

    dir_target = tmp_path / "existing-dir"
    dir_target.mkdir()
    err_warnings = emit_gitlab_integration(run, None, env, dir_target)
    assert len(err_warnings) == 1
    assert "Failed to write GitLab CI summary" in err_warnings[0]


def test_ci_yaml_templates_are_valid() -> None:
    gh_template = yaml.safe_load(
        (REPO_ROOT / "examples/ci/github-actions.yml").read_text(encoding="utf-8")
    )
    assert isinstance(gh_template, dict)
    assert "promptguard" in gh_template["jobs"]

    gl_template = yaml.safe_load(
        (REPO_ROOT / "examples/ci/gitlab-ci.yml").read_text(encoding="utf-8")
    )
    assert isinstance(gl_template, dict)
    assert gl_template["promptguard"]["image"] == "python:3.13-slim"
    assert gl_template["promptguard"]["artifacts"]["when"] == "always"

    live_ci = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert isinstance(live_ci, dict)
    steps = live_ci["jobs"]["verify"]["steps"]
    runs = [step.get("run", "") for step in steps]
    assert any("ruff check" in r for r in runs)
    assert any("pyrefly check" in r for r in runs)
    assert any("pytest" in r for r in runs)
    assert any("OPENAI_BASE_URL" in str(step.get("env", {})) for step in steps)
    assert gl_template["promptguard"]["cache"]["paths"] == [".uv-cache/"]
    self_check_step = next(
        step for step in steps if "OPENAI_BASE_URL" in str(step.get("env", {}))
    )
    assert self_check_step["env"]["NO_PROXY"] == "127.0.0.1,localhost"
    assert "uv run --no-sync python" in self_check_step["run"]
    assert "sleep 1" not in self_check_step["run"]


def test_error_and_skipped_details_in_summary_and_github(tmp_path: Path) -> None:
    err_tr = TestResultRecord(
        test_id="err-1",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="ERROR",
        score=0.0,
        duration_ms=15.0,
        input_tokens=0,
        output_tokens=0,
        final_response_text=None,
        response_sha256=None,
        response_length=None,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=2,
                status="ERROR",
                passed=False,
                score=0.0,
                failure_reason=None,
                error_type="TimeoutError",
                error_message="Request failed with Bearer secret-token-123",
                duration_ms=15.0,
                input_tokens=0,
                output_tokens=0,
                request_id=None,
                finish_reason=None,
                latency_ms=15.0,
                response_text=None,
            ),
        ),
    )
    err_default_tr = TestResultRecord(
        test_id="err-2",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="ERROR",
        score=0.0,
        duration_ms=5.0,
        input_tokens=0,
        output_tokens=0,
        final_response_text=None,
        response_sha256=None,
        response_length=None,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="ERROR",
                passed=False,
                score=0.0,
                failure_reason=None,
                error_type=None,
                error_message=None,
                duration_ms=5.0,
                input_tokens=0,
                output_tokens=0,
                request_id=None,
                finish_reason=None,
                latency_ms=5.0,
                response_text=None,
            ),
        ),
    )
    skipped_tr = TestResultRecord(
        test_id="skip-1",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="SKIPPED",
        score=None,
        duration_ms=0.0,
        input_tokens=0,
        output_tokens=0,
        final_response_text=None,
        response_sha256=None,
        response_length=None,
        attempts=(),
    )

    err_detail = extract_test_failure_detail(err_tr, store_responses=False)
    assert err_detail.startswith("TimeoutError: ")
    assert "secret-token-123" not in err_detail
    assert extract_test_failure_detail(err_default_tr, store_responses=False) == "ProviderError"
    assert extract_test_failure_detail(skipped_tr, store_responses=False) == "Skipped"

    run = _make_run_record(
        test_results=(err_tr, err_default_tr, skipped_tr),
        passed_count=0,
        error_count=2,
        skipped_count=1,
        store_responses=False,
    )
    summary = format_markdown_summary(run)
    assert "## PromptGuard Summary: FAIL" in summary
    assert "secret-token-123" not in summary
    assert "| skip-1 | p1 | gpt-4o-mini | SKIPPED | n/a | 0.0 ms | Skipped |" in summary

    env = CIEnvironment(
        provider="github",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id=None,
        run_url=None,
        summary_path=tmp_path / "summary.md",
    )
    buf = io.StringIO()
    warnings = emit_github_integration(run, None, env, stream=buf)
    assert warnings == []
    output = buf.getvalue()
    assert "::error title=ERROR%3A err-1 (p1)::TimeoutError: " in output
    assert "::error title=ERROR%3A err-2 (p1)::ProviderError" in output
    assert "skip-1" not in output


def test_flaky_multi_attempt_fail_pass_extraction() -> None:
    flaky_fail_pass = TestResultRecord(
        test_id="flaky-multi",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="FLAKY",
        score=0.5,
        duration_ms=20.0,
        input_tokens=10,
        output_tokens=4,
        final_response_text="ok",
        response_sha256="sha-ok",
        response_length=2,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason="expected 'ok', got 'bad'",
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id="req-1",
                finish_reason="stop",
                latency_ms=10.0,
                response_text="bad",
            ),
            AttemptRecord(
                attempt_number=2,
                api_attempts=1,
                status="PASS",
                passed=True,
                score=1.0,
                failure_reason=None,
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id="req-2",
                finish_reason="stop",
                latency_ms=10.0,
                response_text="ok",
            ),
        ),
    )
    assert (
        extract_test_failure_detail(flaky_fail_pass, store_responses=True)
        == "expected 'ok', got 'bad'"
    )
    assert (
        extract_test_failure_detail(flaky_fail_pass, store_responses=False)
        == REDACTED_FAILURE_REASON
    )

    flaky_two_fails_then_pass = TestResultRecord(
        test_id="flaky-multi-2",
        provider_id="p1",
        provider="openai",
        model="gpt-4o-mini",
        status="FLAKY",
        score=0.33,
        duration_ms=30.0,
        input_tokens=15,
        output_tokens=6,
        final_response_text="ok",
        response_sha256="sha-ok",
        response_length=2,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason="first failure",
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id=None,
                finish_reason=None,
                latency_ms=10.0,
                response_text="bad1",
            ),
            AttemptRecord(
                attempt_number=2,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason=None,
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id=None,
                finish_reason=None,
                latency_ms=10.0,
                response_text="bad2",
                assertion_results=(
                    AssertionResultRecord(
                        assertion_type="contains",
                        passed=False,
                        expected="ok",
                        actual="bad2",
                        failure_reason="missing substring 'ok'",
                        weight=1.0,
                        critical=False,
                        severity="error",
                    ),
                ),
            ),
            AttemptRecord(
                attempt_number=3,
                api_attempts=1,
                status="PASS",
                passed=True,
                score=1.0,
                failure_reason=None,
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id=None,
                finish_reason=None,
                latency_ms=10.0,
                response_text="ok",
            ),
        ),
    )
    assert (
        extract_test_failure_detail(flaky_two_fails_then_pass, store_responses=True)
        == "missing substring 'ok'"
    )


def test_emit_github_integration_prevents_workflow_command_injection(tmp_path: Path) -> None:
    injected_tr = TestResultRecord(
        test_id="t1\n::error::injected-id",
        provider_id="p1:a,b%25",
        provider="openai",
        model="gpt-4o-mini",
        status="FAIL",
        score=0.0,
        duration_ms=10.0,
        input_tokens=5,
        output_tokens=2,
        final_response_text="bad",
        response_sha256="sha",
        response_length=3,
        attempts=(
            AttemptRecord(
                attempt_number=1,
                api_attempts=1,
                status="FAIL",
                passed=False,
                score=0.0,
                failure_reason="bad\r\n::add-mask::secret\n100%",
                error_type=None,
                error_message=None,
                duration_ms=10.0,
                input_tokens=5,
                output_tokens=2,
                request_id=None,
                finish_reason=None,
                latency_ms=10.0,
                response_text="bad",
            ),
        ),
    )
    run = _make_run_record(
        test_results=(injected_tr,),
        passed_count=0,
        failed_count=1,
        aborted=True,
        store_responses=True,
    )
    run_with_injected_meta = replace(
        run,
        id="run\r\n::error::injected-run",
        suite_name="suite\n::warning::injected-suite",
    )
    env = CIEnvironment(
        provider="github",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id=None,
        run_url=None,
        summary_path=tmp_path / "summary.md",
    )
    buf = io.StringIO()
    emit_github_integration(run_with_injected_meta, None, env, stream=buf)
    lines = buf.getvalue().splitlines()
    assert len(lines) == 2
    assert all(line.startswith("::error title=") for line in lines)
    assert "t1%0A%3A%3Aerror%3A%3Ainjected-id (p1%3Aa%2Cb%2525)" in lines[0]
    assert "bad%0D%0A::add-mask::secret%0A100%25" in lines[0]
    assert "Run Aborted%3A suite%0A%3A%3Awarning%3A%3Ainjected-suite" in lines[1]

    # Also verify regression command escaping when no test failed/errored
    pass_run = _make_run_record(passed_count=1, failed_count=0, error_count=0, aborted=False)
    pass_run_injected = replace(
        pass_run,
        suite_name="suite\n::error::injected",
    )
    comparison = ComparisonResult(
        current_run_id="run-123",
        baseline_run_id="base\n::error::injected-base",
        compatible=True,
        incompatibility_reason=None,
        pass_rate_delta=0.0,
        average_score_delta=-0.2,
        latency_delta_ms=0.0,
        input_tokens_delta=0,
        output_tokens_delta=0,
        flaky_rate_delta=0.0,
        new_failures=(),
        recovered_tests=(),
        added_tests=(),
        removed_tests=(),
        regression_detected=True,
        score_drop_threshold=0.05,
    )
    buf_reg = io.StringIO()
    emit_github_integration(pass_run_injected, comparison, env, stream=buf_reg)
    reg_lines = buf_reg.getvalue().splitlines()
    assert len(reg_lines) == 1
    assert reg_lines[0].startswith(
        "::error title=Regression Detected%3A suite%0A%3A%3Aerror%3A%3Ainjected::"
    )
    assert "base%0A::error::injected-base" in reg_lines[0]


def test_ci_environment_frozen_and_ref_fallbacks() -> None:
    # covers: AC-1
    env_gh = detect_ci_environment(
        "github",
        {
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_NAME": "main",
        },
    )
    assert env_gh is not None
    assert env_gh.pr_or_mr_id is None
    assert env_gh.branch == "main"

    try:
        env_gh.branch = "other"  # type: ignore[misc]
    except AttributeError:
        pass
    else:
        raise AssertionError("Expected CIEnvironment to be frozen")

    env_gl = detect_ci_environment(
        "gitlab",
        {
            "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME": "",
            "CI_COMMIT_BRANCH": "",
            "CI_COMMIT_REF_NAME": "v1.2.3",
        },
    )
    assert env_gl is not None
    assert env_gl.branch == "v1.2.3"


def test_github_summary_appends_and_gitlab_summary_overwrites(tmp_path: Path) -> None:
    # covers: AC-3, AC-4
    run = _make_run_record()

    gh_summary = tmp_path / "gh-step-summary.md"
    gh_summary.write_text("existing-header\n", encoding="utf-8")
    gh_env = CIEnvironment(
        provider="github",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id=None,
        run_url=None,
        summary_path=gh_summary,
    )
    warnings_gh = emit_github_integration(run, None, gh_env, stream=io.StringIO())
    assert warnings_gh == []
    gh_content = gh_summary.read_text(encoding="utf-8")
    assert gh_content.startswith("existing-header\n")
    assert "## PromptGuard Summary: PASS" in gh_content

    gl_summary = tmp_path / "gl-summary.md"
    gl_summary.write_text("stale-previous-summary\n", encoding="utf-8")
    gl_env = CIEnvironment(
        provider="gitlab",
        commit_sha="abc",
        branch="main",
        pr_or_mr_id=None,
        run_url=None,
        summary_path=None,
    )
    warnings_gl = emit_gitlab_integration(run, None, gl_env, gl_summary)
    assert warnings_gl == []
    gl_content = gl_summary.read_text(encoding="utf-8")
    assert "stale-previous-summary" not in gl_content
    assert gl_content.startswith("## PromptGuard Summary: PASS")
