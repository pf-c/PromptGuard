"""Integration tests for CI environment detection, metadata fallback, and CLI flags."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from promptguard.cli import app
from promptguard.core.models import (
    AttemptRecord,
    EvaluationOutcome,
    SuiteExecutionResult,
    TestExecutionResult,
)
from promptguard.core.runner import SuiteRunner
from promptguard.providers.base import NormalizedResponse, TokenUsage
from promptguard.storage import DatabaseManager, RunRepository
from promptguard.storage.repository import REDACTED_FAILURE_REASON

runner = CliRunner()

SUITE_YAML = """
version: "1"
name: "ci-cli-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "Say hello"
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "hello"
"""


@pytest.fixture(autouse=True)
def _isolate_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear CI environment variables before each test."""
    for var in (
        "GITHUB_ACTIONS",
        "GITHUB_SHA",
        "GITHUB_REF",
        "GITHUB_REF_NAME",
        "GITHUB_HEAD_REF",
        "GITHUB_SERVER_URL",
        "GITHUB_REPOSITORY",
        "GITHUB_RUN_ID",
        "GITHUB_STEP_SUMMARY",
        "GITLAB_CI",
        "CI_COMMIT_SHA",
        "CI_COMMIT_BRANCH",
        "CI_COMMIT_REF_NAME",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
        "CI_MERGE_REQUEST_IID",
        "CI_JOB_URL",
    ):
        monkeypatch.delenv(var, raising=False)


def _mock_result(
    status: str,
    *,
    test_id: str = "t1",
    failure_reason: str | None = None,
    raw_text: str = "hello world",
) -> SuiteExecutionResult:
    resp = NormalizedResponse(
        text=raw_text,
        provider="openai",
        model="gpt-4o-mini",
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        latency_ms=25.0,
        request_id="req-ci",
        finish_reason="stop",
    )
    attempt = AttemptRecord(
        attempt_number=1,
        api_attempts=1,
        status="PASS" if status == "PASS" else "FAIL",
        response=resp,
        evaluation=EvaluationOutcome(
            passed=status == "PASS",
            score=1.0 if status == "PASS" else 0.0,
            failure_reason=failure_reason,
        ),
        error_type=None,
        error_message=None,
        duration_ms=25.0,
    )
    tr = TestExecutionResult(
        test_id=test_id,
        provider_id="openai-mini",
        provider="openai",
        model="gpt-4o-mini",
        status=status,  # type: ignore[arg-type]
        attempts=(attempt,),
        final_response=resp,
        duration_ms=25.0,
    )
    return SuiteExecutionResult(
        suite_name="ci-cli-suite",
        results=(tr,),
        total_duration_ms=25.0,
        aborted=False,
    )


def test_github_ci_happy_path_and_git_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    summary_path = tmp_path / "gh-summary.md"

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", "ci-sha-123")
    monkeypatch.setenv("GITHUB_REF_NAME", "feat/ci-branch")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setattr("promptguard.cli.detect_git_metadata", lambda _cwd=None: (None, "HEAD"))

    async def fake_run(self, suite, **kwargs):
        return _mock_result("FAIL", failure_reason="RAW_SECRET_OUTPUT")

    monkeypatch.setattr(SuiteRunner, "run", fake_run)

    res = runner.invoke(app, ["run", str(suite_path), "--db", str(db_path)])
    assert res.exit_code == 1
    assert "::error title=FAIL%3A t1 (openai-mini)::" in res.stdout
    assert "RAW_SECRET_OUTPUT" not in res.stdout
    assert REDACTED_FAILURE_REASON in res.stdout

    summary_text = summary_path.read_text(encoding="utf-8")
    assert "## PromptGuard Summary: FAIL" in summary_text
    assert "RAW_SECRET_OUTPUT" not in summary_text
    assert REDACTED_FAILURE_REASON in summary_text

    mgr = DatabaseManager(db_path)
    try:
        runs = RunRepository(mgr).list_runs(suite_name="ci-cli-suite")
        assert len(runs) == 1
        assert runs[0].git_commit == "ci-sha-123"
        assert runs[0].git_branch == "feat/ci-branch"
    finally:
        mgr.dispose()


def test_gitlab_ci_summary_and_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    report_dir = tmp_path / "reports"

    monkeypatch.setenv("GITLAB_CI", "true")
    monkeypatch.setenv("CI_COMMIT_SHA", "gl-sha-456")
    monkeypatch.setenv("CI_COMMIT_BRANCH", "gl-branch")

    async def fake_run(self, suite, **kwargs):
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fake_run)

    res = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--report-dir", str(report_dir)],
    )
    assert res.exit_code == 0
    assert (report_dir / "report.junit.xml").exists()
    assert (report_dir / "ci-summary.md").exists()
    assert "## PromptGuard Summary: PASS" in (report_dir / "ci-summary.md").read_text(
        encoding="utf-8"
    )

    custom_summary = tmp_path / "custom" / "gl.md"
    res2 = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--ci-summary", str(custom_summary)],
    )
    assert res2.exit_code == 0
    assert custom_summary.exists()


def test_github_unwritable_summary_preserves_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    bad_summary_dir = tmp_path / "is-a-directory"
    bad_summary_dir.mkdir()

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(bad_summary_dir))

    async def fake_run(self, suite, **kwargs):
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fake_run)

    res = runner.invoke(app, ["run", str(suite_path), "--db", str(db_path)])
    assert res.exit_code == 0
    assert "CI warning:" in res.stderr


def test_strict_flaky_no_ci_and_invalid_ci_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    summary_path = tmp_path / "gh-summary.md"

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))

    async def fake_flaky(self, suite, **kwargs):
        return _mock_result("FLAKY", failure_reason="intermittent")

    monkeypatch.setattr(SuiteRunner, "run", fake_flaky)

    res_strict = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--strict-flaky"],
    )
    assert res_strict.exit_code == 1
    assert "::error title=FLAKY%3A t1 (openai-mini)::" in res_strict.stdout
    assert "## PromptGuard Summary: FAIL" in summary_path.read_text(encoding="utf-8")

    summary_path.unlink()
    res_no_ci = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--no-ci"],
    )
    assert res_no_ci.exit_code == 0
    assert "::warning" not in res_no_ci.stdout
    assert not summary_path.exists()

    called = False

    async def fail_if_called(self, suite, **kwargs):
        nonlocal called
        called = True
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fail_if_called)

    res_conflict = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--no-ci", "--ci", "github"],
    )
    assert res_conflict.exit_code == 2
    assert not called

    res_invalid = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--ci", "unknown"],
    )
    assert res_invalid.exit_code == 2
    assert not called


def test_explicit_ci_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    gh_summary = tmp_path / "gh-explicit.md"
    gl_summary = tmp_path / "gl-explicit.md"

    async def fake_fail(self, suite, **kwargs):
        return _mock_result("FAIL", failure_reason="explicit-ci-fail")

    monkeypatch.setattr(SuiteRunner, "run", fake_fail)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(gh_summary))

    # --ci github forces GitHub integration even without GITHUB_ACTIONS=true
    res_gh = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--ci", "github"],
    )
    assert res_gh.exit_code == 1
    assert "::error title=FAIL%3A t1 (openai-mini)::" in res_gh.stdout
    assert gh_summary.exists()

    # --ci gitlab forces GitLab integration even without GITLAB_CI=true
    res_gl = runner.invoke(
        app,
        [
            "run",
            str(suite_path),
            "--db",
            str(db_path),
            "--ci",
            "gitlab",
            "--ci-summary",
            str(gl_summary),
        ],
    )
    assert res_gl.exit_code == 1
    assert "::error" not in res_gl.stdout
    assert gl_summary.exists()

    # --ci none disables CI integration even when GITHUB_ACTIONS=true
    gh_summary.unlink()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    res_none = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--ci", "none"],
    )
    assert res_none.exit_code == 1
    assert "::error" not in res_none.stdout
    assert not gh_summary.exists()

    # --ci auto detects active GITHUB_ACTIONS=true
    res_auto = runner.invoke(
        app,
        ["run", str(suite_path), "--db", str(db_path), "--ci", "auto"],
    )
    assert res_auto.exit_code == 1
    assert "::error title=FAIL%3A t1 (openai-mini)::" in res_auto.stdout
    assert gh_summary.exists()


def test_gitlab_default_summary_path_and_warning_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITLAB_CI", "true")

    async def fake_pass(self, suite, **kwargs):
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fake_pass)

    res = runner.invoke(app, ["run", str(suite_path), "--db", str(db_path)])
    assert res.exit_code == 0
    default_summary = tmp_path / ".promptguard" / "reports" / "ci-summary.md"
    assert default_summary.exists()
    assert "## PromptGuard Summary: PASS" in default_summary.read_text(encoding="utf-8")

    bad_summary_dir = tmp_path / "existing-dir"
    bad_summary_dir.mkdir()
    res_warn = runner.invoke(
        app,
        [
            "run",
            str(suite_path),
            "--db",
            str(db_path),
            "--ci-summary",
            str(bad_summary_dir),
        ],
    )
    assert res_warn.exit_code == 0
    assert "CI warning:" in res_warn.stderr
    assert "Failed to write GitLab CI summary" in res_warn.stderr


def test_git_metadata_preservation_over_ci_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    summary_path = tmp_path / "gh-summary.md"

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", "ci-sha-123")
    monkeypatch.setenv("GITHUB_REF_NAME", "ci-branch")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setattr(
        "promptguard.cli.detect_git_metadata",
        lambda _cwd=None: ("local-sha-999", "local-feature"),
    )

    async def fake_pass(self, suite, **kwargs):
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fake_pass)

    res = runner.invoke(app, ["run", str(suite_path), "--db", str(db_path)])
    assert res.exit_code == 0

    mgr = DatabaseManager(db_path)
    try:
        runs = RunRepository(mgr).list_runs(suite_name="ci-cli-suite")
        assert len(runs) == 1
        assert runs[0].git_commit == "local-sha-999"
        assert runs[0].git_branch == "local-feature"
    finally:
        mgr.dispose()

    summary_text = summary_path.read_text(encoding="utf-8")
    assert "`local-sha-999`" in summary_text
    assert "`local-feature`" in summary_text


def test_git_commit_head_fallback_and_regression_annotation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # covers: AC-2, AC-3, AC-5
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    summary_path = tmp_path / "gh-summary.md"

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", "ci-sha-head-fallback")
    monkeypatch.setenv("GITHUB_REF_NAME", "ci-branch-fallback")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    monkeypatch.setattr("promptguard.cli.detect_git_metadata", lambda _cwd=None: ("HEAD", None))

    # First run establishes a baseline with score 1.0
    async def fake_pass_baseline(self, suite, **kwargs):
        return _mock_result("PASS")

    monkeypatch.setattr(SuiteRunner, "run", fake_pass_baseline)
    res_base = runner.invoke(app, ["run", str(suite_path), "--db", str(db_path)])
    assert res_base.exit_code == 0

    mgr = DatabaseManager(db_path)
    try:
        runs = RunRepository(mgr).list_runs(suite_name="ci-cli-suite")
        assert len(runs) == 1
        assert runs[0].git_commit == "ci-sha-head-fallback"
        assert runs[0].git_branch == "ci-branch-fallback"
        baseline_id = runs[0].id
    finally:
        mgr.dispose()

    # Second run passes all tests but drops score from 1.0 to 0.5 -> regression_detected=True
    def _mock_lower_score() -> SuiteExecutionResult:
        res = _mock_result("PASS")
        tr = res.results[0]
        lower_attempt = AttemptRecord(
            attempt_number=1,
            api_attempts=1,
            status="PASS",
            response=tr.final_response,
            evaluation=EvaluationOutcome(passed=True, score=0.5, failure_reason=None),
            error_type=None,
            error_message=None,
            duration_ms=25.0,
        )
        lower_tr = TestExecutionResult(
            test_id=tr.test_id,
            provider_id=tr.provider_id,
            provider=tr.provider,
            model=tr.model,
            status="PASS",
            attempts=(lower_attempt,),
            final_response=tr.final_response,
            duration_ms=25.0,
        )
        return SuiteExecutionResult(
            suite_name=res.suite_name,
            results=(lower_tr,),
            total_duration_ms=25.0,
            aborted=False,
        )

    async def fake_pass_lower(self, suite, **kwargs):
        return _mock_lower_score()

    monkeypatch.setattr(SuiteRunner, "run", fake_pass_lower)
    res_reg = runner.invoke(
        app,
        [
            "run",
            str(suite_path),
            "--db",
            str(db_path),
            "--baseline",
            baseline_id,
            "--score-drop-threshold",
            "0.05",
        ],
    )
    assert res_reg.exit_code == 1
    assert "::error title=Regression Detected%3A ci-cli-suite::" in res_reg.stdout
