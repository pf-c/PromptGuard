"""Result aggregation, regression comparison, and report generation."""

from promptguard.reporting.comparison import ComparisonResult, compare_runs
from promptguard.reporting.generator import GeneratedReports, ReportGenerator
from promptguard.reporting.html_report import render_html_report
from promptguard.reporting.json_report import render_json_report
from promptguard.reporting.junit_report import render_junit_report

__all__ = [
    "ComparisonResult",
    "GeneratedReports",
    "ReportGenerator",
    "compare_runs",
    "render_html_report",
    "render_json_report",
    "render_junit_report",
]
