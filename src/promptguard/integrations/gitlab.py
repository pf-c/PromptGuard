"""GitLab CI Markdown summary emitter."""

from __future__ import annotations

from pathlib import Path

from promptguard.integrations.base import CIEnvironment, format_markdown_summary
from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import RunRecord


def emit_gitlab_integration(
    run: RunRecord,
    comparison: ComparisonResult | None,
    env: CIEnvironment,
    output_path: Path,
    strict_flaky: bool = False,
) -> list[str]:
    """Write a deterministic Markdown CI summary file for GitLab CI pipelines."""
    warnings: list[str] = []
    summary = format_markdown_summary(
        run,
        comparison=comparison,
        env=env,
        strict_flaky=strict_flaky,
    )
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(summary, encoding="utf-8")
    except OSError as exc:
        warnings.append(f"Failed to write GitLab CI summary to {output_path}: {exc}")
    return warnings
