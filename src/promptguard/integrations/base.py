"""Shared CI environment detection, escaping, and Markdown summary formatting."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from promptguard.exceptions import ConfigurationError, sanitize_error_message
from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import REDACTED_FAILURE_REASON, RunRecord, TestResultRecord

CIProvider = Literal["github", "gitlab"]
CIMode = Literal["auto", "github", "gitlab", "none"]

_VALID_CI_MODES: frozenset[str] = frozenset({"auto", "github", "gitlab", "none"})
_GITHUB_PR_REF_RE = re.compile(r"^refs/pull/([^/]+)/merge$")


@dataclass(frozen=True, slots=True)
class CIEnvironment:
    """Detected CI runner environment and metadata."""

    provider: CIProvider
    commit_sha: str | None
    branch: str | None
    pr_or_mr_id: str | None
    run_url: str | None
    summary_path: Path | None


def _non_empty(environ: Mapping[str, str], key: str) -> str | None:
    """Return stripped env var value or None when unset or empty."""
    raw = environ.get(key)
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _detect_github_env(environ: Mapping[str, str]) -> CIEnvironment:
    commit_sha = _non_empty(environ, "GITHUB_SHA")
    branch = _non_empty(environ, "GITHUB_HEAD_REF") or _non_empty(environ, "GITHUB_REF_NAME")

    pr_or_mr_id: str | None = None
    ref = _non_empty(environ, "GITHUB_REF")
    if ref is not None:
        match = _GITHUB_PR_REF_RE.match(ref)
        if match is not None:
            pr_or_mr_id = match.group(1)

    server_url = _non_empty(environ, "GITHUB_SERVER_URL")
    repository = _non_empty(environ, "GITHUB_REPOSITORY")
    run_id = _non_empty(environ, "GITHUB_RUN_ID")
    run_url: str | None = None
    if server_url is not None and repository is not None and run_id is not None:
        run_url = f"{server_url.rstrip('/')}/{repository}/actions/runs/{run_id}"

    raw_summary = _non_empty(environ, "GITHUB_STEP_SUMMARY")
    summary_path = Path(raw_summary) if raw_summary is not None else None

    return CIEnvironment(
        provider="github",
        commit_sha=commit_sha,
        branch=branch,
        pr_or_mr_id=pr_or_mr_id,
        run_url=run_url,
        summary_path=summary_path,
    )


def _detect_gitlab_env(environ: Mapping[str, str]) -> CIEnvironment:
    commit_sha = _non_empty(environ, "CI_COMMIT_SHA")
    branch = (
        _non_empty(environ, "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME")
        or _non_empty(environ, "CI_COMMIT_BRANCH")
        or _non_empty(environ, "CI_COMMIT_REF_NAME")
    )
    pr_or_mr_id = _non_empty(environ, "CI_MERGE_REQUEST_IID")
    run_url = _non_empty(environ, "CI_JOB_URL")

    return CIEnvironment(
        provider="gitlab",
        commit_sha=commit_sha,
        branch=branch,
        pr_or_mr_id=pr_or_mr_id,
        run_url=run_url,
        summary_path=None,
    )


def detect_ci_environment(
    mode: CIMode = "auto",
    environ: Mapping[str, str] | None = None,
) -> CIEnvironment | None:
    """Detect the active CI environment from environment variables or explicit mode."""
    if mode not in _VALID_CI_MODES:
        raise ConfigurationError(
            f"Invalid CI mode {mode!r}. Expected one of: auto, github, gitlab, none."
        )
    if mode == "none":
        return None

    env = os.environ if environ is None else environ
    if mode == "github":
        return _detect_github_env(env)
    if mode == "gitlab":
        return _detect_gitlab_env(env)

    if (_non_empty(env, "GITHUB_ACTIONS") or "").lower() == "true":
        return _detect_github_env(env)
    if (_non_empty(env, "GITLAB_CI") or "").lower() == "true":
        return _detect_gitlab_env(env)
    return None


def escape_markdown_cell(text: str) -> str:
    """Escape untrusted text for safe rendering inside a Markdown table cell."""
    escaped = text.replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")
    return escaped.replace("\r\n", "<br>").replace("\r", "<br>").replace("\n", "<br>")


def _escape_markdown_inline(text: str) -> str:
    """Escape untrusted text for safe inline Markdown rendering."""
    return (
        text.replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def resolve_ci_status(
    run: RunRecord,
    *,
    comparison: ComparisonResult | None = None,
    strict_flaky: bool = False,
) -> Literal["PASS", "FAIL"]:
    """Determine the overall CI summary status label."""
    if run.aborted or run.failed_count > 0 or run.error_count > 0:
        return "FAIL"
    if strict_flaky and run.flaky_count > 0:
        return "FAIL"
    if comparison is not None and comparison.regression_detected:
        return "FAIL"
    return "PASS"


def extract_test_failure_detail(
    test_result: TestResultRecord,
    *,
    store_responses: bool,
) -> str:
    """Extract a safe, deterministic failure/error detail string for a test result."""
    if test_result.status == "PASS":
        return ""
    if test_result.status == "SKIPPED":
        return "Skipped"

    for attempt in reversed(test_result.attempts):
        if attempt.status == "ERROR":
            err_type = attempt.error_type or "ProviderError"
            err_msg = sanitize_error_message(attempt.error_message or "")
            return f"{err_type}: {err_msg}" if err_msg else err_type
        if attempt.status == "FAIL":
            if not store_responses:
                return REDACTED_FAILURE_REASON
            if attempt.failure_reason:
                return sanitize_error_message(attempt.failure_reason)
            failed_assertions = [
                ar.failure_reason or ar.assertion_type
                for ar in attempt.assertion_results
                if not ar.passed
            ]
            if failed_assertions:
                return sanitize_error_message("; ".join(failed_assertions))
            return "Assertion failed"

    if not store_responses:
        return REDACTED_FAILURE_REASON
    return ""


def format_markdown_summary(
    run: RunRecord,
    comparison: ComparisonResult | None = None,
    env: CIEnvironment | None = None,
    *,
    strict_flaky: bool = False,
) -> str:
    """Format a deterministic Markdown CI summary from a RunRecord and optional ComparisonResult."""
    status = resolve_ci_status(run, comparison=comparison, strict_flaky=strict_flaky)
    lines: list[str] = [
        f"## PromptGuard Summary: {status}",
        "",
        f"- **Suite:** `{_escape_markdown_inline(run.suite_name)}`",
        f"- **Run ID:** `{_escape_markdown_inline(run.id)}`",
        f"- **Status:** {status}" + (" (aborted)" if run.aborted else ""),
    ]

    branch = run.git_branch or (env.branch if env is not None else None)
    commit = run.git_commit or (env.commit_sha if env is not None else None)
    if branch is not None:
        lines.append(f"- **Branch:** `{_escape_markdown_inline(branch)}`")
    if commit is not None:
        lines.append(f"- **Commit:** `{_escape_markdown_inline(commit)}`")
    if env is not None and env.pr_or_mr_id is not None:
        lines.append(f"- **PR/MR:** `{_escape_markdown_inline(env.pr_or_mr_id)}`")
    if env is not None and env.run_url is not None:
        lines.append(f"- **Run URL:** {env.run_url}")

    lines.extend(
        [
            "",
            "### Metrics",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Pass Rate | {run.pass_rate:.1%} |",
            f"| Average Score | {run.average_score:.3f} |",
            f"| Total Tests | {run.total_tests} |",
            f"| Passed | {run.passed_count} |",
            f"| Failed | {run.failed_count} |",
            f"| Flaky | {run.flaky_count} |",
            f"| Errors | {run.error_count} |",
            f"| Skipped | {run.skipped_count} |",
            f"| Duration | {run.duration_ms:.1f} ms |",
            f"| Input Tokens | {run.total_input_tokens} |",
            f"| Output Tokens | {run.total_output_tokens} |",
        ]
    )

    if comparison is not None:
        lines.extend(
            [
                "",
                "### Baseline Comparison",
                "",
                f"- **Baseline Run ID:** `{_escape_markdown_inline(comparison.baseline_run_id)}`",
                f"- **Compatible:** `{comparison.compatible}`",
                f"- **Regression Detected:** `{comparison.regression_detected}`",
            ]
        )
        if comparison.incompatibility_reason is not None:
            lines.append(
                "- **Incompatibility Reason:** "
                f"{_escape_markdown_inline(comparison.incompatibility_reason)}"
            )

        lines.extend(
            [
                "",
                "| Delta | Value |",
                "| --- | --- |",
                f"| Pass Rate Delta | {comparison.pass_rate_delta:+.1%} |",
                f"| Average Score Delta | {comparison.average_score_delta:+.3f} |",
                f"| Latency Delta | {comparison.latency_delta_ms:+.1f} ms |",
                f"| Input Tokens Delta | {comparison.input_tokens_delta:+d} |",
                f"| Output Tokens Delta | {comparison.output_tokens_delta:+d} |",
                f"| Flaky Rate Delta | {comparison.flaky_rate_delta:+.1%} |",
            ]
        )

        for label, items in (
            ("New Failures", comparison.new_failures),
            ("Recovered Tests", comparison.recovered_tests),
            ("Added Tests", comparison.added_tests),
            ("Removed Tests", comparison.removed_tests),
        ):
            if items:
                formatted = ", ".join(
                    f"`{_escape_markdown_inline(test_id)}@{_escape_markdown_inline(provider_id)}`"
                    for test_id, provider_id in items
                )
                lines.append(f"- **{label}:** {formatted}")

    sorted_results = sorted(
        run.test_results,
        key=lambda item: (item.test_id, item.provider_id),
    )
    if sorted_results:
        lines.extend(
            [
                "",
                "### Test Results",
                "",
                "| Test ID | Provider | Model | Status | Score | Duration | Details |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for tr in sorted_results:
            score_str = f"{tr.score:.3f}" if tr.score is not None else "n/a"
            detail = extract_test_failure_detail(tr, store_responses=run.store_responses)
            lines.append(
                "| "
                + " | ".join(
                    [
                        escape_markdown_cell(tr.test_id),
                        escape_markdown_cell(tr.provider_id),
                        escape_markdown_cell(tr.model),
                        escape_markdown_cell(str(tr.status)),
                        score_str,
                        f"{tr.duration_ms:.1f} ms",
                        escape_markdown_cell(detail) if detail else "-",
                    ]
                )
                + " |"
            )

    lines.append("")
    return "\n".join(lines)
