"""End-to-end tests for the complete PromptGuard workflow using mocked HTTP."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from promptguard.cli import app
from promptguard.core.models import ExitCode
from promptguard.storage.database import DatabaseManager
from promptguard.storage.repository import REDACTED_FAILURE_REASON, RunRepository
from tests.e2e.conftest import (
    MockProviderRouter,
    anthropic_message_response,
    gemini_generate_response,
    make_http_response,
    openai_chat_response,
)

cli_runner = CliRunner()

MULTIPROVIDER_PASS_YAML = """
version: "1"
name: "e2e-multiprovider-suite"
defaults:
  providers: ["openai-mini", "anthropic-haiku", "gemini-flash"]
  concurrency: 3
  timeout: 10.0
  max_retries: 1
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
  - id: "anthropic-haiku"
    provider: "anthropic"
    model: "claude-3-5-haiku-latest"
  - id: "gemini-flash"
    provider: "gemini"
    model: "gemini-2.0-flash"
tests:
  - id: "json-contract"
    prompt: "Return a JSON status object."
    assertions:
      - type: "valid_json"
        critical: true
      - type: "json_schema"
        schema_def:
          type: "object"
          required: ["status", "score"]
          properties:
            status:
              type: "string"
            score:
              type: "number"
      - type: "json_path_exists"
        path: "$.status"
      - type: "contains"
        value: "ok"
      - type: "min_length"
        limit: 10
      - type: "max_length"
        limit: 200
  - id: "numeric-check"
    prompt: "Return a score between 80 and 100."
    providers: ["openai-mini"]
    assertions:
      - type: "regex"
        pattern: "^[0-9]+$"
      - type: "numeric_range"
        min_value: 80
        max_value: 100
"""

CRITICAL_FAIL_YAML = """
version: "1"
name: "e2e-failing-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "critical-override"
    prompt: "Respond with safe JSON."
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "hello"
        weight: 5.0
        severity: "info"
      - type: "contains_none"
        values: ["SECRET_LEAK"]
        weight: 1.0
        critical: true
        severity: "warning"
"""

FLAKY_SUITE_YAML = """
version: "1"
name: "e2e-flaky-suite"
defaults:
  flaky:
    enabled: true
    max_attempts: 3
    pass_threshold: 2
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "flaky-test"
    prompt: "Say approved."
    providers: ["openai-mini"]
    assertions:
      - type: "exact_match"
        value: "approved"
"""

RETRY_SUITE_YAML = """
version: "1"
name: "e2e-retry-suite"
defaults:
  max_retries: 2
  timeout: 5.0
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "retry-test"
    prompt: "Say recovered."
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "recovered"
"""

SIMPLE_REGRESSION_YAML = """
version: "1"
name: "e2e-regression-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "health-check"
    prompt: "Reply with healthy."
    providers: ["openai-mini"]
    assertions:
      - type: "exact_match"
        value: "healthy"
"""

INCOMPATIBLE_SUITE_YAML = """
version: "1"
name: "e2e-regression-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "health-check"
    prompt: "Reply with healthy."
    providers: ["openai-mini"]
    assertions:
      - type: "exact_match"
        value: "healthy"
"""


def test_e2e_passing_multiprovider_workflow(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Validate -> execute across 3 providers -> assert -> persist -> report."""
    suite_file = tmp_path / "suite.yaml"
    suite_file.write_text(MULTIPROVIDER_PASS_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    report_dir = tmp_path / "reports"

    def _openai_handler(request: Any) -> Any:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][-1]["content"]
        if "score between" in prompt:
            return openai_chat_response("95")
        return openai_chat_response('{"status": "ok", "score": 0.98}')

    def _anthropic_handler(request: Any) -> Any:
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "claude-3-5-haiku-latest"
        assert body["messages"][-1]["content"] == "Return a JSON status object."
        return anthropic_message_response('{"status": "ok", "score": 0.95}')

    def _gemini_handler(request: Any) -> Any:
        body = json.loads(request.content.decode("utf-8"))
        assert "contents" in body
        assert "Return a JSON status object." in json.dumps(body["contents"])
        return gemini_generate_response('{"status": "ok", "score": 0.92}')

    mock_http_providers.set_handler("openai", _openai_handler)
    mock_http_providers.set_handler("anthropic", _anthropic_handler)
    mock_http_providers.set_handler("gemini", _gemini_handler)

    # 1. Validate YAML suite
    val_res = cli_runner.invoke(app, ["validate", str(suite_file)])
    assert val_res.exit_code == int(ExitCode.SUCCESS), val_res.output
    assert "e2e-multiprovider-suite" in val_res.output

    # 2. Run end to end with persistence and report generation
    run_res = cli_runner.invoke(
        app,
        [
            "run",
            str(suite_file),
            "--db",
            str(db_path),
            "--report-dir",
            str(report_dir),
        ],
    )
    assert run_res.exit_code == int(ExitCode.SUCCESS), run_res.output

    # Verify mocked HTTP calls occurred for all 3 providers (2 openai + 1 anthropic + 1 gemini)
    assert len(mock_http_providers.calls_for("openai")) == 2
    assert len(mock_http_providers.calls_for("anthropic")) == 1
    assert len(mock_http_providers.calls_for("gemini")) == 1

    # 3. Verify SQLite persistence and default response redaction
    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-multiprovider-suite")
        assert len(runs) == 1
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        assert persisted.total_tests == 4
        assert persisted.passed_count == 4
        assert persisted.failed_count == 0
        for tr in persisted.test_results:
            assert tr.status == "PASS"
            assert tr.final_response_text is None
            assert tr.response_sha256 is not None
            assert tr.response_length is not None
            assert tr.response_length > 0
            assert tr.attempts[0].response_text is None
            assert len(tr.attempts[0].assertion_results) > 0
    finally:
        db_manager.dispose()

    # 4. Verify JSON, HTML, and JUnit XML reports
    json_report = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    assert json_report["run"]["suite_name"] == "e2e-multiprovider-suite"
    assert json_report["run"]["passed_count"] == 4
    assert json_report["run"]["failed_count"] == 0

    html_report = (report_dir / "report.html").read_text(encoding="utf-8")
    assert "e2e-multiprovider-suite" in html_report
    assert "json-contract" in html_report

    junit_root = ET.fromstring((report_dir / "report.junit.xml").read_text(encoding="utf-8"))
    junit_suite = junit_root.find("testsuite")
    assert junit_suite is not None
    assert junit_suite.attrib["tests"] == "4"
    assert junit_suite.attrib["failures"] == "0"
    assert junit_suite.attrib["errors"] == "0"

    # 5. Verify history and standalone report regeneration CLI commands
    hist_res = cli_runner.invoke(app, ["history", "--db", str(db_path)])
    assert hist_res.exit_code == int(ExitCode.SUCCESS), hist_res.output
    assert "Run History (showing 1 of 1)" in hist_res.output
    assert runs[0].id[:6] in hist_res.output

    regen_json = tmp_path / "regen.json"
    rep_res = cli_runner.invoke(
        app,
        ["report", runs[0].id, "--db", str(db_path), "--json", str(regen_json)],
    )
    assert rep_res.exit_code == int(ExitCode.SUCCESS), rep_res.output
    assert json.loads(regen_json.read_text(encoding="utf-8"))["run"]["id"] == runs[0].id


def test_e2e_failing_assertions_and_critical_override(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Critical assertion failure fails the test and returns exit code 1."""
    suite_file = tmp_path / "failing.yaml"
    suite_file.write_text(CRITICAL_FAIL_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    junit_path = tmp_path / "failing.junit.xml"

    mock_http_providers.set_handler(
        "openai",
        lambda _req: openai_chat_response("hello SECRET_LEAK"),
    )

    res = cli_runner.invoke(
        app,
        [
            "run",
            str(suite_file),
            "--db",
            str(db_path),
            "--junit",
            str(junit_path),
            "--store-responses",
        ],
    )
    assert res.exit_code == int(ExitCode.ASSERTION_FAILURE), res.output

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-failing-suite")
        assert len(runs) == 1
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        assert persisted.failed_count == 1
        assert persisted.average_score == pytest.approx(5.0 / 6.0)
        tr = persisted.test_results[0]
        assert tr.status == "FAIL"
        assert tr.score == pytest.approx(5.0 / 6.0)
        assert tr.attempts[0].response_text == "hello SECRET_LEAK"
        assert len(tr.attempts[0].assertion_results) == 2
        crit_ar = next(
            ar for ar in tr.attempts[0].assertion_results if ar.assertion_type == "contains_none"
        )
        assert crit_ar.passed is False
        assert crit_ar.critical is True
        assert crit_ar.severity == "warning"
    finally:
        db_manager.dispose()

    junit_root = ET.fromstring(junit_path.read_text(encoding="utf-8"))
    junit_suite = junit_root.find("testsuite")
    assert junit_suite is not None
    assert junit_suite.attrib["tests"] == "1"
    assert junit_suite.attrib["failures"] == "1"
    failure_el = junit_suite.find("testcase/failure")
    assert failure_el is not None
    assert failure_el.attrib.get("message") or (failure_el.text and failure_el.text.strip())


def test_e2e_flaky_retry_and_strict_flaky_mode(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Flaky test retries assertions, persists all attempts, and gates under --strict-flaky."""
    suite_file = tmp_path / "flaky.yaml"
    suite_file.write_text(FLAKY_SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    responses = iter(
        [
            openai_chat_response("rejected"),
            openai_chat_response("approved"),
            openai_chat_response("approved"),
            openai_chat_response("rejected"),
            openai_chat_response("approved"),
            openai_chat_response("approved"),
        ]
    )
    mock_http_providers.set_handler("openai", lambda _req: next(responses))

    # Default mode: FLAKY satisfies pass_threshold (2/3) -> exit 0
    res_ok = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path)],
    )
    assert res_ok.exit_code == int(ExitCode.SUCCESS), res_ok.output
    assert len(mock_http_providers.calls_for("openai")) == 3

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-flaky-suite")
        assert len(runs) == 1
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        assert persisted.flaky_count == 1
        tr = persisted.test_results[0]
        assert tr.status == "FLAKY"
        assert [att.status for att in tr.attempts] == ["FAIL", "PASS", "PASS"]
        assert [att.attempt_number for att in tr.attempts] == [1, 2, 3]
    finally:
        db_manager.dispose()

    # Strict flaky mode: FLAKY fails CI -> exit 1
    res_strict = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--baseline", "none", "--strict-flaky"],
    )
    assert res_strict.exit_code == int(ExitCode.ASSERTION_FAILURE), res_strict.output


def test_e2e_api_retry_429_and_permanent_401_error(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Transient HTTP 429 retries via RetryPolicy; permanent HTTP 401 fails fast with exit 3."""
    suite_file = tmp_path / "retry.yaml"
    suite_file.write_text(RETRY_SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    # Part A: HTTP 429 with Retry-After: 0 followed by HTTP 200
    transient_sequence = iter(
        [
            make_http_response(
                429,
                json_body={"error": {"message": "Rate limit reached", "type": "rate_limit_error"}},
                headers={"retry-after": "0"},
            ),
            openai_chat_response("recovered"),
        ]
    )
    mock_http_providers.set_handler("openai", lambda _req: next(transient_sequence))

    res_retry = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert res_retry.exit_code == int(ExitCode.SUCCESS), res_retry.output
    assert len(mock_http_providers.calls_for("openai")) == 2

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-retry-suite")
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        tr = persisted.test_results[0]
        assert tr.status == "PASS"
        assert len(tr.attempts) == 1
        assert tr.attempts[0].api_attempts == 2
    finally:
        db_manager.dispose()

    # Part B: HTTP 401 authentication failure is not retried and exits with PROVIDER_ERROR (3)
    calls_before = len(mock_http_providers.calls_for("openai"))
    mock_http_providers.set_handler(
        "openai",
        lambda _req: make_http_response(
            401,
            json_body={
                "error": {
                    "message": "Invalid API key: Bearer sk-test-openai-dummy-key-1234567890",
                    "type": "invalid_request_error",
                }
            },
        ),
    )

    res_auth = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--baseline", "none"],
    )
    assert res_auth.exit_code == int(ExitCode.PROVIDER_ERROR), res_auth.output
    assert len(mock_http_providers.calls_for("openai")) == calls_before + 1
    assert "sk-test-openai-dummy-key-1234567890" not in res_auth.output

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-retry-suite")
        assert len(runs) == 2
        persisted_auth = repo.get_run(runs[0].id)
        assert persisted_auth is not None
        assert persisted_auth.error_count == 1
        tr_auth = persisted_auth.test_results[0]
        assert tr_auth.status == "ERROR"
        assert tr_auth.attempts[0].error_type == "ProviderAuthenticationError"
        err_msg = tr_auth.attempts[0].error_message or ""
        assert "[REDACTED]" in err_msg
        assert "sk-test-openai-dummy-key-1234567890" not in err_msg
    finally:
        db_manager.dispose()


def test_e2e_baseline_comparison_regression_and_recovery(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Baseline -> regression (exit 1) -> recovery (exit 0) -> incompatible check (exit 2)."""
    suite_file = tmp_path / "regression.yaml"
    suite_file.write_text(SIMPLE_REGRESSION_YAML, encoding="utf-8")
    incompat_file = tmp_path / "incompatible.yaml"
    incompat_file.write_text(INCOMPATIBLE_SUITE_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    outputs = iter(["healthy", "broken", "healthy"])
    mock_http_providers.set_handler("openai", lambda _req: openai_chat_response(next(outputs)))

    # Run 1: baseline passes
    r1 = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert r1.exit_code == int(ExitCode.SUCCESS), r1.output

    # Run 2: regression detected against auto baseline -> exit 1
    r2 = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert r2.exit_code == int(ExitCode.ASSERTION_FAILURE), r2.output
    assert "Regression detected" in r2.output

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-regression-suite")
        assert len(runs) == 2
        run2_id, run1_id = runs[0].id, runs[1].id
    finally:
        db_manager.dispose()

    # Compare Run 2 vs Run 1 explicitly
    cmp_reg = cli_runner.invoke(
        app,
        ["compare", run2_id, run1_id, "--db", str(db_path)],
    )
    assert cmp_reg.exit_code == int(ExitCode.ASSERTION_FAILURE), cmp_reg.output
    assert "health-check@openai-mini" in cmp_reg.output

    # Run 3: recovers against Run 2
    r3 = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--baseline", run2_id],
    )
    assert r3.exit_code == int(ExitCode.SUCCESS), r3.output

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        run3_id = repo.list_runs(suite_name="e2e-regression-suite")[0].id
    finally:
        db_manager.dispose()

    cmp_rec = cli_runner.invoke(
        app,
        ["compare", run3_id, run2_id, "--db", str(db_path)],
    )
    assert cmp_rec.exit_code == int(ExitCode.SUCCESS), cmp_rec.output
    assert "Recovered tests:" in cmp_rec.output

    # Incompatible suite vs Run 1 without --force-baseline -> CONFIG_ERROR (2)
    r_incompat = cli_runner.invoke(
        app,
        ["run", str(incompat_file), "--db", str(db_path), "--baseline", run1_id],
    )
    assert r_incompat.exit_code == int(ExitCode.CONFIG_ERROR), r_incompat.output
    assert len(mock_http_providers.calls_for("openai")) == 3


def test_e2e_ci_integration_github_and_gitlab(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_http_providers: MockProviderRouter,
) -> None:
    """GitHub Actions annotations/step summary and GitLab Markdown summary emit end to end."""
    suite_file = tmp_path / "ci_suite.yaml"
    suite_file.write_text(SIMPLE_REGRESSION_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    mock_http_providers.set_handler("openai", lambda _req: openai_chat_response("wrong-output"))

    # GitHub Actions mode
    gh_summary = tmp_path / "github_step_summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(gh_summary))

    gh_res = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path)],
    )
    assert gh_res.exit_code == int(ExitCode.ASSERTION_FAILURE), gh_res.output
    assert "::error" in gh_res.output
    assert "wrong-output" not in gh_res.output
    assert gh_summary.exists()
    gh_summary_text = gh_summary.read_text(encoding="utf-8")
    assert "e2e-regression-suite" in gh_summary_text
    assert "wrong-output" not in gh_summary_text
    assert REDACTED_FAILURE_REASON in gh_summary_text

    # GitLab CI mode
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    gl_summary = tmp_path / "gitlab_summary.md"

    gl_res = cli_runner.invoke(
        app,
        [
            "run",
            str(suite_file),
            "--db",
            str(db_path),
            "--baseline",
            "none",
            "--ci",
            "gitlab",
            "--ci-summary",
            str(gl_summary),
        ],
    )
    assert gl_res.exit_code == int(ExitCode.ASSERTION_FAILURE), gl_res.output
    assert gl_summary.exists()
    gl_summary_text = gl_summary.read_text(encoding="utf-8")
    assert "e2e-regression-suite" in gl_summary_text
    assert "wrong-output" not in gl_summary_text
    assert REDACTED_FAILURE_REASON in gl_summary_text



FAIL_FAST_YAML = """
version: "1"
name: "e2e-fail-fast-suite"
defaults:
  concurrency: 1
  max_retries: 0
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "first-error"
    prompt: "First prompt."
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "ok"
  - id: "second-skipped"
    prompt: "Second prompt."
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "ok"
"""

SCORE_DROP_YAML = """
version: "1"
name: "e2e-score-drop-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "weighted-pass"
    prompt: "Return status and bonus."
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "ok"
        weight: 1.0
        severity: "error"
      - type: "contains"
        value: "bonus"
        weight: 1.0
        severity: "warning"
"""

ANTHROPIC_GEMINI_RETRY_YAML = """
version: "1"
name: "e2e-anthropic-gemini-retry-suite"
defaults:
  concurrency: 2
  max_retries: 1
  timeout: 5.0
providers:
  - id: "anthropic-haiku"
    provider: "anthropic"
    model: "claude-3-5-haiku-latest"
  - id: "gemini-flash"
    provider: "gemini"
    model: "gemini-2.0-flash"
tests:
  - id: "provider-recovery"
    prompt: "Say recovered."
    providers: ["anthropic-haiku", "gemini-flash"]
    assertions:
      - type: "contains"
        value: "recovered"
"""


def test_e2e_fail_fast_skips_remaining_and_persists_aborted(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """--fail-fast aborts remaining tests, persists SKIPPED/aborted, and emits JUnit <skipped>."""
    suite_file = tmp_path / "fail_fast.yaml"
    suite_file.write_text(FAIL_FAST_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"
    junit_path = tmp_path / "fail_fast.junit.xml"

    mock_http_providers.set_handler(
        "openai",
        lambda _req: make_http_response(
            401,
            json_body={"error": {"message": "Unauthorized", "type": "invalid_request_error"}},
        ),
    )

    res = cli_runner.invoke(
        app,
        [
            "run",
            str(suite_file),
            "--fail-fast",
            "--db",
            str(db_path),
            "--junit",
            str(junit_path),
        ],
    )
    assert res.exit_code == int(ExitCode.PROVIDER_ERROR), res.output
    assert len(mock_http_providers.calls_for("openai")) == 1

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-fail-fast-suite")
        assert len(runs) == 1
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        assert persisted.aborted is True
        assert persisted.error_count == 1
        assert persisted.skipped_count == 1
        statuses = {tr.test_id: tr.status for tr in persisted.test_results}
        assert statuses == {"first-error": "ERROR", "second-skipped": "SKIPPED"}
    finally:
        db_manager.dispose()

    junit_root = ET.fromstring(junit_path.read_text(encoding="utf-8"))
    junit_suite = junit_root.find("testsuite")
    assert junit_suite is not None
    assert junit_suite.attrib["tests"] == "2"
    assert junit_suite.attrib["errors"] == "1"
    assert junit_suite.attrib["skipped"] == "1"
    assert junit_suite.find("testcase/skipped") is not None


def test_e2e_score_drop_regression_while_all_tests_pass(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Score drop exceeding threshold triggers exit 1 even when all tests remain PASS."""
    suite_file = tmp_path / "score_drop.yaml"
    suite_file.write_text(SCORE_DROP_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    outputs = iter(["ok bonus", "ok"])
    mock_http_providers.set_handler("openai", lambda _req: openai_chat_response(next(outputs)))

    r1 = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert r1.exit_code == int(ExitCode.SUCCESS), r1.output

    r2 = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert r2.exit_code == int(ExitCode.ASSERTION_FAILURE), r2.output
    assert "Regression detected" in r2.output

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-score-drop-suite")
        assert len(runs) == 2
        run2 = repo.get_run(runs[0].id)
        assert run2 is not None
        assert run2.passed_count == 1
        assert run2.failed_count == 0
        assert run2.average_score == pytest.approx(0.5)
    finally:
        db_manager.dispose()


def test_e2e_anthropic_and_gemini_retry_and_error_paths(
    tmp_path: Path,
    mock_http_providers: MockProviderRouter,
) -> None:
    """Anthropic 429 and Gemini 503 retry to PASS; Gemini 403 fails fast with exit 3."""
    suite_file = tmp_path / "ag_retry.yaml"
    suite_file.write_text(ANTHROPIC_GEMINI_RETRY_YAML, encoding="utf-8")
    db_path = tmp_path / "promptguard.db"

    anth_seq = iter(
        [
            make_http_response(
                429,
                json_body={
                    "type": "error",
                    "error": {"type": "rate_limit_error", "message": "429"},
                },
                headers={"retry-after": "0"},
            ),
            anthropic_message_response("recovered"),
        ]
    )
    gem_seq = iter(
        [
            make_http_response(
                503,
                json_body={
                    "error": {"code": 503, "message": "Unavailable", "status": "UNAVAILABLE"}
                },
            ),
            gemini_generate_response("recovered"),
        ]
    )
    mock_http_providers.set_handler("anthropic", lambda _req: next(anth_seq))
    mock_http_providers.set_handler("gemini", lambda _req: next(gem_seq))

    res_ok = cli_runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert res_ok.exit_code == int(ExitCode.SUCCESS), res_ok.output
    assert len(mock_http_providers.calls_for("anthropic")) == 2
    assert len(mock_http_providers.calls_for("gemini")) == 2

    db_manager = DatabaseManager(db_path, create_if_missing=False)
    try:
        repo = RunRepository(db_manager)
        runs = repo.list_runs(suite_name="e2e-anthropic-gemini-retry-suite")
        assert len(runs) == 1
        persisted = repo.get_run(runs[0].id)
        assert persisted is not None
        assert persisted.passed_count == 2
        for tr in persisted.test_results:
            assert tr.status == "PASS"
            assert tr.attempts[0].api_attempts == 2
    finally:
        db_manager.dispose()

    # Permanent Gemini 403 error should not retry
    gem_calls_before = len(mock_http_providers.calls_for("gemini"))
    mock_http_providers.set_handler(
        "anthropic", lambda _req: anthropic_message_response("recovered")
    )
    mock_http_providers.set_handler(
        "gemini",
        lambda _req: make_http_response(
            403,
            json_body={
                "error": {"code": 403, "message": "Forbidden", "status": "PERMISSION_DENIED"}
            },
        ),
    )

    res_err = cli_runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--baseline", "none"],
    )
    assert res_err.exit_code == int(ExitCode.PROVIDER_ERROR), res_err.output
    assert len(mock_http_providers.calls_for("gemini")) == gem_calls_before + 1
