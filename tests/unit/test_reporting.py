"""Unit tests for regression comparison and deterministic report generation."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from promptguard.exceptions import PromptGuardError
from promptguard.reporting import (
    ReportGenerator,
    compare_runs,
    render_html_report,
    render_json_report,
    render_junit_report,
)
from promptguard.storage.repository import (
    REDACTED_FAILURE_REASON,
    AssertionResultRecord,
    AttemptRecord,
    RunRecord,
    TestResultRecord,
)


def _make_test_result(
    test_id: str,
    provider_id: str = "openai-mini",
    *,
    status: str = "PASS",
    score: float | None = 1.0,
    response_text: str | None = "model output",
    failure_reason: str | None = None,
    error_message: str | None = None,
) -> TestResultRecord:
    att_status = (
        "ERROR" if status == "ERROR" else ("PASS" if status in ("PASS", "FLAKY") else "FAIL")
    )
    att = AttemptRecord(
        attempt_number=1,
        api_attempts=1,
        status=att_status,
        passed=None if status in ("ERROR", "SKIPPED") else status in ("PASS", "FLAKY"),
        score=score,
        failure_reason=failure_reason,
        error_type="ProviderError" if error_message else None,
        error_message=error_message,
        duration_ms=25.0,
        input_tokens=10,
        output_tokens=5,
        request_id="req-1",
        finish_reason="stop",
        latency_ms=25.0,
        response_text=response_text,
        assertion_results=(
            AssertionResultRecord(
                assertion_type="contains",
                passed=status in ("PASS", "FLAKY"),
                expected='"ok"',
                actual=response_text,
                failure_reason=failure_reason,
                weight=1.0,
                critical=False,
                severity="error",
            ),
        ),
    )
    return TestResultRecord(
        test_id=test_id,
        provider_id=provider_id,
        provider="openai",
        model="gpt-4o-mini",
        status=status,
        score=score,
        duration_ms=25.0,
        input_tokens=10,
        output_tokens=5,
        final_response_text=response_text,
        response_sha256="abc123def4567890",
        response_length=len(response_text) if response_text else 0,
        attempts=() if status == "SKIPPED" else (att,),
    )


def _make_run(
    run_id: str,
    results: tuple[TestResultRecord, ...],
    *,
    suite_name: str = "suite",
    suite_signature: str = "sig-1",
    duration_ms: float = 100.0,
    store_responses: bool = False,
) -> RunRecord:
    total = len(results)
    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    flaky = sum(1 for r in results if r.status == "FLAKY")
    error = sum(1 for r in results if r.status == "ERROR")
    skipped = sum(1 for r in results if r.status == "SKIPPED")
    scores = [r.score for r in results if r.score is not None]
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    return RunRecord(
        id=run_id,
        suite_name=suite_name,
        suite_hash="hash-1",
        suite_signature=suite_signature,
        started_at=now,
        finished_at=now + timedelta(seconds=1),
        duration_ms=duration_ms,
        aborted=False,
        pass_rate=(passed + flaky) / total if total else 0.0,
        average_score=sum(scores) / len(scores) if scores else 0.0,
        total_tests=total,
        passed_count=passed,
        failed_count=failed,
        flaky_count=flaky,
        error_count=error,
        skipped_count=skipped,
        total_input_tokens=sum(r.input_tokens or 0 for r in results),
        total_output_tokens=sum(r.output_tokens or 0 for r in results),
        baseline_run_id=None,
        git_commit="deadbeef",
        git_branch="main",
        store_responses=store_responses,
        test_results=results,
    )


def test_compare_runs_detects_regressions_and_skipped_transitions() -> None:
    """PASS/FLAKY -> SKIPPED or FAIL counts as new_failures; removed tests are not passing."""
    baseline = _make_run(
        "base-1",
        (
            _make_test_result("t1", status="PASS", score=1.0),
            _make_test_result("t2", status="FLAKY", score=1.0),
            _make_test_result("t3", status="FAIL", score=0.0),
            _make_test_result("t_removed", status="PASS", score=1.0),
        ),
        duration_ms=100.0,
    )
    current = _make_run(
        "curr-1",
        (
            _make_test_result("t1", status="FAIL", score=0.0),
            _make_test_result("t2", status="SKIPPED", score=None),
            _make_test_result("t3", status="PASS", score=1.0),
            _make_test_result("t_added", status="PASS", score=1.0),
        ),
        duration_ms=150.0,
    )

    comp = compare_runs(current, baseline)
    assert comp.compatible is True
    assert comp.new_failures == (("t1", "openai-mini"), ("t2", "openai-mini"))
    assert comp.recovered_tests == (("t3", "openai-mini"),)
    assert comp.added_tests == (("t_added", "openai-mini"),)
    assert comp.removed_tests == (("t_removed", "openai-mini"),)
    assert comp.latency_delta_ms == pytest.approx(50.0)
    assert comp.regression_detected is True


def test_compare_runs_score_drop_threshold() -> None:
    """Score drop exceeding threshold triggers regression even with no new failures."""
    baseline = _make_run("b", (_make_test_result("t1", status="PASS", score=0.90),))
    current = _make_run("c", (_make_test_result("t1", status="PASS", score=0.80),))

    comp = compare_runs(current, baseline, score_drop_threshold=0.05)
    assert comp.new_failures == ()
    assert comp.average_score_delta == pytest.approx(-0.10)
    assert comp.regression_detected is True

    comp_relaxed = compare_runs(current, baseline, score_drop_threshold=0.20)
    assert comp_relaxed.regression_detected is False


def test_compare_runs_incompatibility() -> None:
    """Mismatched suite_name or suite_signature sets compatible=False."""
    base = _make_run("b", (_make_test_result("t1"),), suite_signature="sig-a")
    curr = _make_run("c", (_make_test_result("t1"),), suite_signature="sig-b")
    comp = compare_runs(curr, base)
    assert comp.compatible is False
    assert comp.incompatibility_reason is not None


def test_reports_are_byte_identical_and_redact_by_default() -> None:
    """JSON, HTML, and JUnit XML are deterministic and omit raw responses when disabled."""
    run = _make_run(
        "run-1",
        (
            _make_test_result(
                "t1",
                status="FAIL",
                score=0.0,
                response_text="SECRET_TOKEN_XYZ",
                failure_reason="Expected ok, got SECRET_TOKEN_XYZ",
            ),
        ),
        store_responses=False,
    )

    json_a = render_json_report(run)
    json_b = render_json_report(run)
    assert json_a == json_b
    assert "SECRET_TOKEN_XYZ" not in json_a
    parsed = json.loads(json_a)
    assert parsed["test_results"][0]["final_response_text"] is None
    assert parsed["test_results"][0]["attempts"][0]["failure_reason"] == REDACTED_FAILURE_REASON

    html_a = render_html_report(run)
    html_b = render_html_report(run)
    assert html_a == html_b
    assert "SECRET_TOKEN_XYZ" not in html_a

    junit_a = render_junit_report(run)
    junit_b = render_junit_report(run)
    assert junit_a == junit_b
    assert "SECRET_TOKEN_XYZ" not in junit_a


def test_html_report_escapes_untrusted_model_output() -> None:
    """HTML report escapes script tags in untrusted response text and test IDs."""
    run = _make_run(
        "run-xss",
        (
            _make_test_result(
                "<script>alert(1)</script>",
                status="PASS",
                response_text="<img src=x onerror=alert(2)>",
            ),
        ),
        store_responses=True,
    )
    html = render_html_report(run)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x onerror=alert(2)>" not in html
    assert "&lt;img src=x onerror=alert(2)&gt;" in html


def test_junit_report_flaky_and_strict_flaky() -> None:
    """JUnit maps FLAKY to passing + <system-out>, or <failure> when strict_flaky=True."""
    run = _make_run(
        "run-flaky",
        (_make_test_result("t_flaky", provider_id="p1", status="FLAKY", score=1.0),),
    )

    xml_normal = render_junit_report(run, strict_flaky=False)
    root_normal = ET.fromstring(xml_normal)
    ts_normal = root_normal.find("testsuite")
    assert ts_normal is not None
    assert ts_normal.attrib["failures"] == "0"
    tc_normal = ts_normal.find("testcase")
    assert tc_normal is not None
    assert tc_normal.attrib["classname"] == "p1:gpt-4o-mini"
    assert tc_normal.attrib["name"] == "t_flaky"
    assert tc_normal.find("system-out") is not None
    assert tc_normal.find("failure") is None

    xml_strict = render_junit_report(run, strict_flaky=True)
    root_strict = ET.fromstring(xml_strict)
    ts_strict = root_strict.find("testsuite")
    assert ts_strict is not None
    assert ts_strict.attrib["failures"] == "1"
    tc_strict = ts_strict.find("testcase")
    assert tc_strict is not None
    assert tc_strict.find("failure") is not None


def test_report_generator_writes_files_and_wraps_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ReportGenerator writes all requested formats and wraps OSError in PromptGuardError."""
    run = _make_run("run-gen", (_make_test_result("t1"),))
    out_dir = tmp_path / "reports"
    reports = ReportGenerator().generate(run, report_dir=out_dir)

    assert reports.json_path == out_dir / "report.json"
    assert reports.html_path == out_dir / "report.html"
    assert reports.junit_path == out_dir / "report.junit.xml"
    assert reports.json_path.exists()
    assert reports.html_path.exists()
    assert reports.junit_path.exists()

    def _fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", _fail_write)
    with pytest.raises(PromptGuardError, match="Failed to write report"):
        ReportGenerator().generate(run, json_path=tmp_path / "fail.json")


def test_html_report_renders_comparison_and_error_skipped_states() -> None:
    """HTML report renders regression/ok/incompatibility banners and ERROR/SKIPPED details."""
    base = _make_run(
        "base-html",
        (
            _make_test_result("t1", status="PASS", score=1.0),
            _make_test_result("t2", status="FAIL", score=0.0),
            _make_test_result("t_old", status="PASS", score=1.0),
        ),
    )
    curr = _make_run(
        "curr-html",
        (
            _make_test_result("t1", status="FAIL", score=0.0, failure_reason="bad"),
            _make_test_result("t2", status="PASS", score=1.0),
            _make_test_result(
                "t_err",
                status="ERROR",
                score=None,
                response_text=None,
                error_message="Timeout <script>alert(9)</script>",
            ),
            _make_test_result("t_skip", status="SKIPPED", score=None, response_text=None),
        ),
    )
    comp = compare_runs(curr, base)
    html_reg = render_html_report(curr, comparison=comp)
    assert "Regression detected against baseline." in html_reg
    assert "<code>base-html</code>" in html_reg
    assert "<code>t1@openai-mini</code>" in html_reg
    assert "<code>t2@openai-mini</code>" in html_reg
    assert "<code>t_err@openai-mini</code>" in html_reg
    assert "<code>t_old@openai-mini</code>" in html_reg
    assert "status-ERROR" in html_reg
    assert "status-SKIPPED" in html_reg
    assert "Attempt 1 error (ProviderError):" in html_reg
    assert "Timeout &lt;script&gt;alert(9)&lt;/script&gt;" in html_reg
    assert "<script>alert(9)</script>" not in html_reg

    # Compatible non-regression and incompatible comparison banner
    ok_comp = compare_runs(base, base)
    html_ok = render_html_report(base, comparison=ok_comp)
    assert "No regression detected against baseline." in html_ok

    incompat_base = _make_run("other", (_make_test_result("t1"),), suite_name="other-suite")
    incompat_comp = compare_runs(curr, incompat_base)
    html_incompat = render_html_report(curr, comparison=incompat_comp)
    assert "Compatibility warning:" in html_incompat


def test_junit_report_error_skipped_and_xml_sanitization() -> None:
    """JUnit renders <error>, <skipped>, and strips invalid XML control characters."""
    run = _make_run(
        "run-junit-edge",
        (
            _make_test_result(
                "t_err\x00\x0b",
                provider_id="p\x1f1",
                status="ERROR",
                score=None,
                response_text=None,
                error_message="boom\x00\x08\x7f",
            ),
            _make_test_result(
                "t_skip",
                status="SKIPPED",
                score=None,
                response_text=None,
            ),
            _make_test_result(
                "t_fail",
                status="FAIL",
                score=0.0,
                response_text="bad\x0c",
                failure_reason="failed\x01reason",
            ),
        ),
        suite_name="suite\x00name",
        store_responses=True,
    )

    xml_text = render_junit_report(run)
    root = ET.fromstring(xml_text)
    ts = root.find("testsuite")
    assert ts is not None
    assert ts.attrib["name"] == "suitename"
    assert ts.attrib["tests"] == "3"
    assert ts.attrib["failures"] == "1"
    assert ts.attrib["errors"] == "1"
    assert ts.attrib["skipped"] == "1"

    cases = {tc.attrib["name"]: tc for tc in ts.findall("testcase")}
    err_tc = cases["t_err"]
    assert err_tc.attrib["classname"] == "p1:gpt-4o-mini"
    err_el = err_tc.find("error")
    assert err_el is not None
    assert err_el.attrib["type"] == "ProviderError"
    assert err_el.attrib["message"] == "boom"
    assert err_el.text == "boom"

    skip_tc = cases["t_skip"]
    skip_el = skip_tc.find("skipped")
    assert skip_el is not None
    assert skip_el.attrib["message"] == "Test skipped"

    fail_tc = cases["t_fail"]
    fail_el = fail_tc.find("failure")
    assert fail_el is not None
    assert fail_el.attrib["message"] == "failedreason"


def test_compare_runs_edge_cases_and_validation() -> None:
    """covers: AC-4 - negative threshold, suite_name mismatch, and empty runs."""
    base_empty = _make_run("b0", (), suite_name="suite-a")
    curr_empty = _make_run("c0", (), suite_name="suite-a")

    with pytest.raises(ValueError, match="score_drop_threshold"):
        compare_runs(curr_empty, base_empty, score_drop_threshold=-0.01)

    comp_empty = compare_runs(curr_empty, base_empty)
    assert comp_empty.compatible is True
    assert comp_empty.flaky_rate_delta == 0.0
    assert comp_empty.regression_detected is False

    curr_other_name = _make_run("c1", (), suite_name="suite-b")
    comp_mismatch = compare_runs(curr_other_name, base_empty)
    assert comp_mismatch.compatible is False
    assert comp_mismatch.incompatibility_reason is not None
    assert "Suite name mismatch" in comp_mismatch.incompatibility_reason


def test_report_generator_noop_and_explicit_path_override(tmp_path: Path) -> None:
    """covers: AC-5 - ReportGenerator skips no-op and honors explicit path overrides."""
    run = _make_run("run-gen", (_make_test_result("t1"),))
    generator = ReportGenerator()

    noop = generator.generate(run)
    assert noop.json_path is None
    assert noop.html_path is None
    assert noop.junit_path is None

    report_dir = tmp_path / "dir_reports"
    custom_json = tmp_path / "custom" / "override.json"
    written = generator.generate(
        run,
        report_dir=report_dir,
        json_path=custom_json,
    )
    assert written.json_path == custom_json
    assert custom_json.exists()
    assert not (report_dir / "report.json").exists()
    assert (report_dir / "report.html").exists()
    assert (report_dir / "report.junit.xml").exists()
