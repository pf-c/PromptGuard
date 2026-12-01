"""Report generation orchestration for JSON, HTML, and JUnit XML formats."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from promptguard.exceptions import PromptGuardError
from promptguard.reporting.comparison import ComparisonResult
from promptguard.reporting.html_report import render_html_report
from promptguard.reporting.json_report import render_json_report
from promptguard.reporting.junit_report import render_junit_report
from promptguard.storage.repository import RunRecord


@dataclass(frozen=True, slots=True)
class GeneratedReports:
    """Paths to report files written by ReportGenerator."""

    json_path: Path | None = None
    html_path: Path | None = None
    junit_path: Path | None = None


class ReportGenerator:
    """Coordinates deterministic generation of JSON, HTML, and JUnit XML reports."""

    def generate(
        self,
        run: RunRecord,
        *,
        comparison: ComparisonResult | None = None,
        report_dir: Path | None = None,
        json_path: Path | None = None,
        html_path: Path | None = None,
        junit_path: Path | None = None,
        strict_flaky: bool = False,
    ) -> GeneratedReports:
        """Render and write all requested report formats, wrapping OSError in PromptGuardError."""
        resolved_json = json_path if json_path is not None else (
            report_dir / "report.json" if report_dir is not None else None
        )
        resolved_html = html_path if html_path is not None else (
            report_dir / "report.html" if report_dir is not None else None
        )
        resolved_junit = junit_path if junit_path is not None else (
            report_dir / "report.junit.xml" if report_dir is not None else None
        )

        if resolved_json is not None:
            _write_text(resolved_json, render_json_report(run, comparison))

        if resolved_html is not None:
            _write_text(resolved_html, render_html_report(run, comparison))

        if resolved_junit is not None:
            _write_text(
                resolved_junit,
                render_junit_report(run, strict_flaky=strict_flaky),
            )

        return GeneratedReports(
            json_path=resolved_json,
            html_path=resolved_html,
            junit_path=resolved_junit,
        )


def _write_text(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise PromptGuardError(f"Failed to write report to {path}: {exc}") from exc
