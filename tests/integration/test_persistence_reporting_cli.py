"""Integration tests for persistence, baseline comparison, and reporting CLI commands."""

from __future__ import annotations

import json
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

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolate_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent live CI environment variables from triggering CI output during unrelated tests."""
    for var in ("GITHUB_ACTIONS", "GITLAB_CI", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(var, raising=False)

SUITE_A_YAML = """
version: "1"
name: "e2e-suite"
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

SUITE_B_YAML = """
version: "1"
name: "e2e-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "Say hello"
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "hello"
"""


def _mock_suite_result(status: str, *, score: float = 1.0) -> SuiteExecutionResult:
    resp = NormalizedResponse(
        text="hello world",
        provider="openai",
        model="gpt-4o-mini",
        usage=TokenUsage(input_tokens=12, output_tokens=4, total_tokens=16),
        latency_ms=30.0,
        request_id="req-e2e",
        finish_reason="stop",
    )
    if status == "ERROR":
        attempt = AttemptRecord(
            attempt_number=1,
            api_attempts=1,
            status="ERROR",
            response=None,
            evaluation=None,
            error_type="ProviderServerError",
            error_message="503 unavailable",
            duration_ms=30.0,
        )
        tr = TestExecutionResult(
            test_id="t1",
            provider_id="openai-mini",
            provider="openai",
            model="gpt-4o-mini",
            status="ERROR",
            attempts=(attempt,),
            final_response=None,
            duration_ms=30.0,
        )
    else:
        passed = status in ("PASS", "FLAKY")
        attempt = AttemptRecord(
            attempt_number=1,
            api_attempts=1,
            status="PASS" if passed else "FAIL",
            response=resp,
            evaluation=EvaluationOutcome(
                passed=passed,
                score=score,
                failure_reason=None if passed else "Assertion failed",
            ),
            error_type=None,
            error_message=None,
            duration_ms=30.0,
        )
        tr = TestExecutionResult(
            test_id="t1",
            provider_id="openai-mini",
            provider="openai",
            model="gpt-4o-mini",
            status=status,  # type: ignore[arg-type]
            attempts=(attempt,),
            final_response=resp,
            duration_ms=30.0,
        )
    return SuiteExecutionResult(
        suite_name="e2e-suite",
        results=(tr,),
        total_duration_ms=35.0,
    )


def test_cli_run_persists_compares_and_generates_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run persists to SQLite, auto-selects baseline, gates regressions, and writes reports."""
    suite_file = tmp_path / "suite.yaml"
    suite_file.write_text(SUITE_A_YAML, encoding="utf-8")
    db_path = tmp_path / "pg.db"
    report_dir = tmp_path / "reports"

    outcomes = [
        _mock_suite_result("PASS", score=1.0),
        _mock_suite_result("PASS", score=0.80),  # score drop > 0.05 -> regression!
        _mock_suite_result("ERROR", score=0.0),  # ERROR -> exit 3 takes precedence over 1
    ]

    async def _fake_run(self: object, suite: object, **_kwargs: object) -> SuiteExecutionResult:
        return outcomes.pop(0)

    monkeypatch.setattr(SuiteRunner, "run", _fake_run)

    res1 = runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--report-dir", str(report_dir)],
    )
    assert res1.exit_code == 0
    assert (report_dir / "report.json").exists()
    assert (report_dir / "report.html").exists()
    assert (report_dir / "report.junit.xml").exists()

    payload1 = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    run1_id = payload1["run"]["id"]
    assert payload1["comparison"] is None

    # Second run: score dropped from 1.0 to 0.80 -> regression -> exit 1
    res2 = runner.invoke(
        app,
        ["run", str(suite_file), "--db", str(db_path), "--json", str(tmp_path / "r2.json")],
    )
    assert res2.exit_code == 1
    assert "Regression detected" in res2.output
    payload2 = json.loads((tmp_path / "r2.json").read_text(encoding="utf-8"))
    assert payload2["comparison"]["baseline_run_id"] == run1_id
    assert payload2["comparison"]["regression_detected"] is True

    # Third run: ERROR + regression -> exit 3 (PROVIDER_ERROR precedence)
    res3 = runner.invoke(app, ["run", str(suite_file), "--db", str(db_path)])
    assert res3.exit_code == 3


def test_cli_history_compare_and_report_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standalone history, compare, and report commands work and exit 2 on missing DB."""
    db_path = tmp_path / "history.db"

    # Missing DB -> exit 2 for all three standalone commands
    assert runner.invoke(app, ["history", "--db", str(db_path)]).exit_code == 2
    assert runner.invoke(app, ["compare", "a", "b", "--db", str(db_path)]).exit_code == 2
    assert runner.invoke(app, ["report", "a", "--db", str(db_path)]).exit_code == 2

    suite_a = tmp_path / "suite_a.yaml"
    suite_a.write_text(SUITE_A_YAML, encoding="utf-8")
    suite_b = tmp_path / "suite_b.yaml"
    suite_b.write_text(SUITE_B_YAML, encoding="utf-8")

    outcomes = [
        _mock_suite_result("PASS", score=1.0),
        _mock_suite_result("FAIL", score=0.0),
        _mock_suite_result("PASS", score=1.0),
    ]

    async def _fake_run(self: object, suite: object, **_kwargs: object) -> SuiteExecutionResult:
        return outcomes.pop(0)

    monkeypatch.setattr(SuiteRunner, "run", _fake_run)

    r1_json = tmp_path / "r1.json"
    r2_json = tmp_path / "r2.json"
    r3_json = tmp_path / "r3.json"
    assert runner.invoke(
        app, ["run", str(suite_a), "--db", str(db_path), "--json", str(r1_json)]
    ).exit_code == 0
    assert runner.invoke(
        app, ["run", str(suite_a), "--db", str(db_path), "--json", str(r2_json)]
    ).exit_code == 1
    assert runner.invoke(
        app, ["run", str(suite_b), "--db", str(db_path), "--json", str(r3_json)]
    ).exit_code == 0

    id1 = json.loads(r1_json.read_text(encoding="utf-8"))["run"]["id"]
    id2 = json.loads(r2_json.read_text(encoding="utf-8"))["run"]["id"]
    id3 = json.loads(r3_json.read_text(encoding="utf-8"))["run"]["id"]

    # History pagination
    hist = runner.invoke(app, ["history", "--db", str(db_path), "--limit", "2", "--offset", "0"])
    assert hist.exit_code == 0
    assert "showing 2 of 3" in hist.output

    # Compare compatible regression -> exit 1
    cmp_fail = runner.invoke(app, ["compare", id2, id1, "--db", str(db_path)])
    assert cmp_fail.exit_code == 1

    # Compare incompatible without --force-baseline -> exit 2; with --force-baseline -> exit 0
    cmp_incompat = runner.invoke(app, ["compare", id3, id1, "--db", str(db_path)])
    assert cmp_incompat.exit_code == 2
    cmp_forced = runner.invoke(
        app, ["compare", id3, id1, "--db", str(db_path), "--force-baseline"]
    )
    assert cmp_forced.exit_code == 0

    # Report default output directory (.promptguard/reports/<run_id>)
    monkeypatch.chdir(tmp_path)
    rep = runner.invoke(app, ["report", id2, "--db", str(db_path)])
    assert rep.exit_code == 0
    default_dir = tmp_path / ".promptguard" / "reports" / id2
    assert (default_dir / "report.json").exists()
    assert (default_dir / "report.html").exists()
    assert (default_dir / "report.junit.xml").exists()


def test_cli_baseline_score_threshold_and_error_exit_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI handles --baseline, --score-drop-threshold, report --baseline auto, and error exits."""
    from promptguard.exceptions import PromptGuardError, StorageError
    from promptguard.reporting import ReportGenerator
    from promptguard.storage import RunRepository

    db_path = tmp_path / "cli_opts.db"
    suite_a = tmp_path / "suite_a.yaml"
    suite_a.write_text(SUITE_A_YAML, encoding="utf-8")
    suite_b = tmp_path / "suite_b.yaml"
    suite_b.write_text(SUITE_B_YAML, encoding="utf-8")

    outcomes = [
        _mock_suite_result("PASS", score=1.0),
        _mock_suite_result("PASS", score=0.80),
        _mock_suite_result("PASS", score=0.80),
        _mock_suite_result("PASS", score=1.0),
    ]

    async def _fake_run(self: object, suite: object, **_kwargs: object) -> SuiteExecutionResult:
        return outcomes.pop(0)

    monkeypatch.setattr(SuiteRunner, "run", _fake_run)

    r1_json = tmp_path / "r1.json"
    r2_json = tmp_path / "r2.json"
    r3_json = tmp_path / "r3.json"
    r4_json = tmp_path / "r4.json"

    res_r1 = runner.invoke(
        app, ["run", str(suite_a), "--db", str(db_path), "--json", str(r1_json)]
    )
    assert res_r1.exit_code == 0
    id1 = json.loads(r1_json.read_text(encoding="utf-8"))["run"]["id"]

    # Score dropped 0.20 vs id1, but --score-drop-threshold 0.25 suppresses regression -> exit 0
    res_relaxed = runner.invoke(
        app,
        [
            "run",
            str(suite_a),
            "--db",
            str(db_path),
            "--baseline",
            id1,
            "--score-drop-threshold",
            "0.25",
            "--json",
            str(r2_json),
        ],
    )
    assert res_relaxed.exit_code == 0
    id2 = json.loads(r2_json.read_text(encoding="utf-8"))["run"]["id"]

    # --baseline none skips comparison even when compatible runs exist
    res_none = runner.invoke(
        app,
        ["run", str(suite_a), "--db", str(db_path), "--baseline", "none", "--json", str(r3_json)],
    )
    assert res_none.exit_code == 0
    assert json.loads(r3_json.read_text(encoding="utf-8"))["comparison"] is None

    # Save an incompatible run (suite_b)
    res_r4 = runner.invoke(
        app, ["run", str(suite_b), "--db", str(db_path), "--json", str(r4_json)]
    )
    assert res_r4.exit_code == 0
    id_b = json.loads(r4_json.read_text(encoding="utf-8"))["run"]["id"]

    # Incompatible explicit baseline on `run` exits 2 without --force-baseline
    assert (
        runner.invoke(
            app, ["run", str(suite_a), "--db", str(db_path), "--baseline", id_b]
        ).exit_code
        == 2
    )

    # `report <latest> --baseline auto` compares against previous run (not itself)
    rep_latest = tmp_path / "rep_latest.json"
    assert (
        runner.invoke(
            app,
            [
                "report",
                id2,
                "--db",
                str(db_path),
                "--baseline",
                "auto",
                "--json",
                str(rep_latest),
            ],
        ).exit_code
        == 0
    )
    rep_latest_payload = json.loads(rep_latest.read_text(encoding="utf-8"))
    assert rep_latest_payload["comparison"] is not None
    assert rep_latest_payload["comparison"]["baseline_run_id"] == id1

    # `report <oldest> --baseline auto` does not compare against future runs or itself
    rep_oldest = tmp_path / "rep_oldest.json"
    assert (
        runner.invoke(
            app,
            [
                "report",
                id1,
                "--db",
                str(db_path),
                "--baseline",
                "auto",
                "--json",
                str(rep_oldest),
            ],
        ).exit_code
        == 0
    )
    assert json.loads(rep_oldest.read_text(encoding="utf-8"))["comparison"] is None

    # Invalid --score-drop-threshold -> exit 2 across run, compare, report
    for cmd in (
        ["run", str(suite_a), "--db", str(db_path), "--score-drop-threshold", "-0.1"],
        ["compare", id2, id1, "--db", str(db_path), "--score-drop-threshold", "-0.1"],
        ["report", id2, "--db", str(db_path), "--score-drop-threshold", "-0.1"],
    ):
        assert runner.invoke(app, cmd).exit_code == 2

    # Missing run IDs in compare and report -> exit 2
    assert runner.invoke(app, ["report", "missing-id", "--db", str(db_path)]).exit_code == 2
    assert runner.invoke(app, ["compare", "missing-id", id1, "--db", str(db_path)]).exit_code == 2
    assert runner.invoke(app, ["compare", id1, "missing-id", "--db", str(db_path)]).exit_code == 2

    # `history --suite` filters runs
    hist_filtered = runner.invoke(
        app, ["history", "--db", str(db_path), "--suite", "e2e-suite"]
    )
    assert hist_filtered.exit_code == 0
    assert "showing 4 of 4" in hist_filtered.output
    hist_empty = runner.invoke(
        app, ["history", "--db", str(db_path), "--suite", "nonexistent-suite"]
    )
    assert hist_empty.exit_code == 0
    assert "showing 0 of 0" in hist_empty.output

    # StorageError in standalone commands and run -> exit 4
    def _raise_storage(*_args: object, **_kwargs: object) -> object:
        raise StorageError("disk I/O error")

    monkeypatch.setattr(RunRepository, "list_runs", _raise_storage)
    assert runner.invoke(app, ["history", "--db", str(db_path)]).exit_code == 4

    monkeypatch.setattr(RunRepository, "get_run", _raise_storage)
    assert runner.invoke(app, ["compare", id2, id1, "--db", str(db_path)]).exit_code == 4
    assert runner.invoke(app, ["report", id2, "--db", str(db_path)]).exit_code == 4

    monkeypatch.setattr(RunRepository, "resolve_baseline", _raise_storage)
    assert runner.invoke(app, ["run", str(suite_a), "--db", str(db_path)]).exit_code == 4

    # PromptGuardError from ReportGenerator.generate -> exit 4
    monkeypatch.undo()

    def _raise_report_err(*_args: object, **_kwargs: object) -> object:
        raise PromptGuardError("cannot write report")

    monkeypatch.setattr(ReportGenerator, "generate", _raise_report_err)
    assert (
        runner.invoke(
            app, ["report", id2, "--db", str(db_path), "--json", str(tmp_path / "x.json")]
        ).exit_code
        == 4
    )


def test_cli_run_store_responses_and_force_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """covers: AC-2, AC-3, AC-5, AC-6 - --store-responses and --force-baseline CLI flags."""
    db_path = tmp_path / "store_force.db"
    suite_a = tmp_path / "suite_a.yaml"
    suite_a.write_text(SUITE_A_YAML, encoding="utf-8")
    suite_b = tmp_path / "suite_b.yaml"
    suite_b.write_text(SUITE_B_YAML, encoding="utf-8")

    outcomes = [
        _mock_suite_result("PASS", score=1.0),
        _mock_suite_result("PASS", score=1.0),
    ]

    async def _fake_run(self: object, suite: object, **_kwargs: object) -> SuiteExecutionResult:
        return outcomes.pop(0)

    monkeypatch.setattr(SuiteRunner, "run", _fake_run)

    b_json = tmp_path / "b.json"
    res_b = runner.invoke(
        app,
        ["run", str(suite_b), "--db", str(db_path), "--store-responses", "--json", str(b_json)],
    )
    assert res_b.exit_code == 0
    b_payload = json.loads(b_json.read_text(encoding="utf-8"))
    assert b_payload["run"]["store_responses"] is True
    assert b_payload["test_results"][0]["final_response_text"] == "hello world"
    id_b = b_payload["run"]["id"]

    a_json = tmp_path / "a.json"
    res_a = runner.invoke(
        app,
        [
            "run",
            str(suite_a),
            "--db",
            str(db_path),
            "--baseline",
            id_b,
            "--force-baseline",
            "--json",
            str(a_json),
        ],
    )
    assert res_a.exit_code == 0
    a_payload = json.loads(a_json.read_text(encoding="utf-8"))
    assert a_payload["comparison"]["baseline_run_id"] == id_b
    assert a_payload["comparison"]["compatible"] is False
