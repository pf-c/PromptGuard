"""GitHub Actions workflow annotations and job summary emitter."""

from __future__ import annotations

import sys
from typing import TextIO

from promptguard.integrations.base import (
    CIEnvironment,
    extract_test_failure_detail,
    format_markdown_summary,
)
from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import RunRecord


def escape_workflow_message(value: str) -> str:
    """Escape GitHub Actions workflow command message delimiters."""
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_workflow_property(value: str) -> str:
    """Escape GitHub Actions workflow command property values (e.g., title=)."""
    return (
        escape_workflow_message(value)
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def _format_workflow_command(level: str, title: str, message: str) -> str:
    safe_title = escape_workflow_property(title)
    safe_message = escape_workflow_message(message)
    return f"::{level} title={safe_title}::{safe_message}"


def emit_github_integration(
    run: RunRecord,
    comparison: ComparisonResult | None,
    env: CIEnvironment,
    strict_flaky: bool = False,
    stream: TextIO | None = None,
) -> list[str]:
    """Emit raw GitHub workflow commands and append the job summary to GITHUB_STEP_SUMMARY."""
    out = sys.stdout if stream is None else stream
    warnings: list[str] = []

    sorted_results = sorted(
        run.test_results,
        key=lambda item: (item.test_id, item.provider_id),
    )

    for tr in sorted_results:
        if tr.status in ("FAIL", "ERROR"):
            level = "error"
        elif tr.status == "FLAKY":
            level = "error" if strict_flaky else "warning"
        else:
            continue

        title = f"{tr.status}: {tr.test_id} ({tr.provider_id})"
        detail = extract_test_failure_detail(tr, store_responses=run.store_responses)
        message = detail or f"Test {tr.test_id} on {tr.provider_id} finished with {tr.status}."
        out.write(_format_workflow_command(level, title, message) + "\n")

    if run.aborted:
        out.write(
            _format_workflow_command(
                "error",
                f"Run Aborted: {run.suite_name}",
                f"Suite {run.suite_name} (run {run.id}) aborted before completion.",
            )
            + "\n"
        )

    if (
        comparison is not None
        and comparison.regression_detected
        and run.failed_count == 0
        and run.error_count == 0
    ):
        out.write(
            _format_workflow_command(
                "error",
                f"Regression Detected: {run.suite_name}",
                (
                    f"Average score delta {comparison.average_score_delta:+.3f} "
                    f"against baseline {comparison.baseline_run_id} "
                    f"(threshold {comparison.score_drop_threshold:.3f})."
                ),
            )
            + "\n"
        )

    out.flush()

    summary = format_markdown_summary(
        run,
        comparison=comparison,
        env=env,
        strict_flaky=strict_flaky,
    )
    if env.summary_path is None:
        warnings.append("GITHUB_STEP_SUMMARY is not set; skipped writing GitHub job summary.")
        return warnings

    try:
        env.summary_path.parent.mkdir(parents=True, exist_ok=True)
        with env.summary_path.open("a", encoding="utf-8") as handle:
            handle.write(summary)
            if not summary.endswith("\n"):
                handle.write("\n")
    except OSError as exc:
        warnings.append(f"Failed to write GitHub job summary to {env.summary_path}: {exc}")

    return warnings
