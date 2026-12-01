"""Command-line interface for PromptGuard."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from promptguard.core.loader import load_suite
from promptguard.core.models import ExitCode, SuiteExecutionResult, SuiteLoadResult
from promptguard.core.runner import SuiteRunner
from promptguard.exceptions import (
    ConfigurationError,
    PromptGuardError,
    ProviderError,
    ProviderUnsupportedCapabilityError,
    StorageError,
    SuiteLoadError,
    SuiteValidationError,
    sanitize_error_message,
)
from promptguard.integrations import (
    CIEnvironment,
    CIMode,
    detect_ci_environment,
    emit_github_integration,
    emit_gitlab_integration,
)
from promptguard.reporting import ComparisonResult, GeneratedReports, ReportGenerator, compare_runs
from promptguard.storage import (
    DatabaseManager,
    RunMetadata,
    RunRecord,
    RunRepository,
    compute_suite_hash,
    compute_suite_signature,
    detect_git_metadata,
    resolve_db_path,
)

app = typer.Typer(
    name="promptguard",
    help="Deterministic LLM regression-testing framework.",
    no_args_is_help=True,
)

_stdout = Console()
_stderr = Console(stderr=True)


def _validate_or_exit(path: Path) -> SuiteLoadResult:
    """Load and validate a suite, exiting with code 2 on configuration errors."""
    try:
        return load_suite(path)
    except SuiteLoadError as exc:
        _stderr.print(f"[bold red]Configuration load error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR)) from exc
    except SuiteValidationError as exc:
        _stderr.print(f"[bold red]{escape(str(exc))}[/bold red]")
        for issue in exc.issues:
            _stderr.print(
                f"  [cyan]{escape(issue.location)}[/cyan]: {escape(issue.message)}",
                soft_wrap=True,
            )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR)) from exc


def _print_warnings(result: SuiteLoadResult) -> None:
    """Render any non-fatal validation warnings."""
    if not result.warnings:
        return
    for warning in result.warnings:
        _stderr.print(
            f"[yellow]Warning[/yellow] [cyan]{escape(warning.location)}[/cyan]: "
            f"{escape(warning.message)}"
        )


def determine_exit_code(
    execution_result: SuiteExecutionResult,
    *,
    strict_flaky: bool = False,
    comparison: ComparisonResult | None = None,
) -> ExitCode:
    """Map a completed SuiteExecutionResult and comparison to the deterministic CLI ExitCode."""
    statuses = {item.status for item in execution_result.results}
    if "ERROR" in statuses or execution_result.aborted:
        return ExitCode.PROVIDER_ERROR
    if "FAIL" in statuses:
        return ExitCode.ASSERTION_FAILURE
    if strict_flaky and "FLAKY" in statuses:
        return ExitCode.ASSERTION_FAILURE
    if comparison is not None and comparison.regression_detected:
        return ExitCode.ASSERTION_FAILURE
    return ExitCode.SUCCESS


def _render_summary_table(execution_result: SuiteExecutionResult) -> None:
    """Render a Rich summary table of suite execution results to stdout."""
    table = Table(title=f"Suite: {escape(execution_result.suite_name)}")
    table.add_column("Test ID", style="cyan")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Status")
    table.add_column("Attempts", justify="right")
    table.add_column("Duration (ms)", justify="right")

    status_styles = {
        "PASS": "green",
        "FAIL": "red",
        "FLAKY": "yellow",
        "ERROR": "bold red",
        "SKIPPED": "dim",
    }

    for item in execution_result.results:
        style = status_styles.get(item.status, "white")
        table.add_row(
            escape(item.test_id),
            escape(item.provider_id),
            escape(item.model),
            f"[{style}]{item.status}[/{style}]",
            str(len(item.attempts)),
            f"{item.duration_ms:.1f}",
        )

    _stdout.print(table)
    _stdout.print(
        f"Completed {len(execution_result.results)} item(s) in "
        f"{execution_result.total_duration_ms:.1f} ms"
    )


def _render_comparison_summary(comparison: ComparisonResult) -> None:
    """Render a Rich regression comparison summary to stdout."""
    table = Table(title=f"Baseline Comparison (vs {escape(comparison.baseline_run_id[:8])})")
    table.add_column("Metric", style="cyan")
    table.add_column("Delta", justify="right")

    table.add_row("Pass rate", f"{comparison.pass_rate_delta:+.3f}")
    table.add_row("Average score", f"{comparison.average_score_delta:+.3f}")
    table.add_row("Latency (ms)", f"{comparison.latency_delta_ms:+.1f}")
    table.add_row("Input tokens", f"{comparison.input_tokens_delta:+d}")
    table.add_row("Output tokens", f"{comparison.output_tokens_delta:+d}")
    table.add_row("Flaky rate", f"{comparison.flaky_rate_delta:+.3f}")
    _stdout.print(table)

    if not comparison.compatible and comparison.incompatibility_reason:
        _stdout.print(
            f"[yellow]Compatibility warning:[/yellow] {escape(comparison.incompatibility_reason)}"
        )
    if comparison.new_failures:
        formatted = ", ".join(f"{t}@{p}" for t, p in comparison.new_failures)
        _stdout.print(f"[red]New failures:[/red] {escape(formatted)}")
    if comparison.recovered_tests:
        formatted = ", ".join(f"{t}@{p}" for t, p in comparison.recovered_tests)
        _stdout.print(f"[green]Recovered tests:[/green] {escape(formatted)}")
    if comparison.added_tests:
        formatted = ", ".join(f"{t}@{p}" for t, p in comparison.added_tests)
        _stdout.print(f"[cyan]Added tests:[/cyan] {escape(formatted)}")
    if comparison.removed_tests:
        formatted = ", ".join(f"{t}@{p}" for t, p in comparison.removed_tests)
        _stdout.print(f"[yellow]Removed tests:[/yellow] {escape(formatted)}")

    if comparison.regression_detected:
        _stdout.print("[bold red]Regression detected.[/bold red]")
    else:
        _stdout.print("[bold green]No regression detected.[/bold green]")


def _print_generated_reports(reports: GeneratedReports) -> None:
    """Print paths of any written report files."""
    written = [
        ("JSON", reports.json_path),
        ("HTML", reports.html_path),
        ("JUnit", reports.junit_path),
    ]
    for label, path in written:
        if path is not None:
            _stdout.print(f"Wrote {label} report: [cyan]{escape(str(path))}[/cyan]")


def _open_existing_db_or_exit(db: Path | None) -> DatabaseManager:
    """Open an existing SQLite database, exiting with code 2 if missing or 4 on StorageError."""
    resolved = resolve_db_path(db)
    if str(resolved) != ":memory:" and not resolved.exists():
        _stderr.print(
            f"[bold red]Configuration error:[/bold red] Database file does not exist: "
            f"{escape(str(resolved))}"
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))

    try:
        return DatabaseManager(resolved, create_if_missing=False)
    except StorageError as exc:
        _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc


def _validate_threshold_or_exit(score_drop_threshold: float) -> None:
    if score_drop_threshold < 0.0:
        _stderr.print(
            "[bold red]Configuration error:[/bold red] "
            "--score-drop-threshold must be >= 0.0"
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))


def _resolve_ci_or_exit(*, ci: str, no_ci: bool) -> CIEnvironment | None:
    if no_ci and ci != "auto":
        _stderr.print(
            "[bold red]Configuration error:[/bold red] "
            "--no-ci cannot be combined with an explicit --ci value."
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))

    effective_mode = "none" if no_ci else ci
    try:
        return detect_ci_environment(mode=cast(CIMode, effective_mode))
    except ConfigurationError as exc:
        _stderr.print(f"[bold red]Configuration error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR)) from exc


@app.command()
def validate(
    path: Annotated[
        Path,
        typer.Argument(help="Path to the YAML test suite file."),
    ],
) -> None:
    """Validate a PromptGuard YAML test suite without making network calls."""
    result = _validate_or_exit(path)
    _print_warnings(result)

    suite = result.suite
    _stdout.print(
        f"[bold green]Valid suite:[/bold green] {escape(repr(suite.name))} "
        f"({len(suite.providers)} provider(s), {len(suite.tests)} test(s))"
    )
    raise typer.Exit(code=int(ExitCode.SUCCESS))


def _flatten_exceptions(exc: BaseException) -> list[BaseException]:
    """Iteratively unwrap ExceptionGroup instances into leaf exceptions."""
    leaves: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if isinstance(current, BaseExceptionGroup):
            stack.extend(reversed(current.exceptions))
        else:
            leaves.append(current)
    return leaves


def _classify_exception(exc: BaseException) -> tuple[str, ExitCode]:
    """Map an exception to its user-facing error label and CLI exit code."""
    if isinstance(exc, ProviderUnsupportedCapabilityError):
        return ("Capability error", ExitCode.CONFIG_ERROR)
    if isinstance(exc, ProviderError):
        return ("Provider error", ExitCode.PROVIDER_ERROR)
    if isinstance(exc, ConfigurationError):
        return ("Configuration error", ExitCode.CONFIG_ERROR)
    if isinstance(exc, StorageError):
        return ("Storage error", ExitCode.INTERNAL_ERROR)
    if isinstance(exc, PromptGuardError):
        return ("PromptGuard error", ExitCode.INTERNAL_ERROR)
    return ("Internal error", ExitCode.INTERNAL_ERROR)


def _exit_code_for_exceptions(leaves: list[BaseException]) -> ExitCode:
    """Choose the deterministic CLI exit code for one or more leaf exceptions."""
    codes = {_classify_exception(leaf)[1] for leaf in leaves}
    if ExitCode.INTERNAL_ERROR in codes:
        return ExitCode.INTERNAL_ERROR
    if ExitCode.PROVIDER_ERROR in codes:
        return ExitCode.PROVIDER_ERROR
    if ExitCode.CONFIG_ERROR in codes:
        return ExitCode.CONFIG_ERROR
    return ExitCode.INTERNAL_ERROR


@app.command()
def run(
    path: Annotated[
        Path,
        typer.Argument(help="Path to the YAML test suite file."),
    ],
    fail_fast: Annotated[
        bool,
        typer.Option("--fail-fast", help="Stop remaining tests on the first ERROR or FAIL."),
    ] = False,
    strict_flaky: Annotated[
        bool,
        typer.Option("--strict-flaky", help="Treat FLAKY test outcomes as CI failures."),
    ] = False,
    strict_capabilities: Annotated[
        bool,
        typer.Option(
            "--strict-capabilities",
            help="Fail on unsupported provider parameters such as seed.",
        ),
    ] = False,
    db: Annotated[
        Path | None,
        typer.Option("--db", help="Path to SQLite database file (default: PROMPTGUARD_DB)."),
    ] = None,
    baseline: Annotated[
        str,
        typer.Option("--baseline", help="Baseline selection: auto, <run_id>, or none."),
    ] = "auto",
    force_baseline: Annotated[
        bool,
        typer.Option(
            "--force-baseline",
            help="Allow comparing against an incompatible baseline run.",
        ),
    ] = False,
    store_responses: Annotated[
        bool,
        typer.Option(
            "--store-responses",
            help="Persist raw model responses in SQLite and reports.",
        ),
    ] = False,
    score_drop_threshold: Annotated[
        float,
        typer.Option(
            "--score-drop-threshold",
            help="Maximum allowed average score drop before flagging a regression.",
        ),
    ] = 0.05,
    report_dir: Annotated[
        Path | None,
        typer.Option("--report-dir", help="Directory to write report.json, .html, and .junit.xml."),
    ] = None,
    json_path: Annotated[
        Path | None,
        typer.Option("--json", help="Write JSON report to this file path."),
    ] = None,
    html_path: Annotated[
        Path | None,
        typer.Option("--html", help="Write HTML report to this file path."),
    ] = None,
    junit_path: Annotated[
        Path | None,
        typer.Option("--junit", help="Write JUnit XML report to this file path."),
    ] = None,
    ci: Annotated[
        str,
        typer.Option("--ci", help="CI integration mode: auto, github, gitlab, or none."),
    ] = "auto",
    no_ci: Annotated[
        bool,
        typer.Option("--no-ci", help="Disable CI annotations and summary output."),
    ] = False,
    ci_summary: Annotated[
        Path | None,
        typer.Option("--ci-summary", help="Path to write GitLab CI Markdown summary."),
    ] = None,
) -> None:
    """Validate, execute, persist, compare, and report a PromptGuard YAML test suite."""
    _validate_threshold_or_exit(score_drop_threshold)
    ci_env = _resolve_ci_or_exit(ci=ci, no_ci=no_ci)

    load_result = _validate_or_exit(path)
    if strict_capabilities and load_result.warnings:
        _stderr.print("[bold red]Capability error:[/bold red]")
        for warning in load_result.warnings:
            _stderr.print(
                f"  [cyan]{escape(warning.location)}[/cyan]: {escape(warning.message)}",
                soft_wrap=True,
            )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))
    _print_warnings(load_result)

    suite = load_result.suite
    suite_hash = compute_suite_hash(suite)
    suite_signature = compute_suite_signature(suite)

    try:
        db_manager = DatabaseManager(db, create_if_missing=True)
    except StorageError as exc:
        _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

    try:
        repo = RunRepository(db_manager)
        try:
            baseline_record = repo.resolve_baseline(
                suite_name=suite.name,
                suite_signature=suite_signature,
                baseline=baseline,
                force=force_baseline,
            )
        except ConfigurationError as exc:
            _stderr.print(f"[bold red]Configuration error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.CONFIG_ERROR)) from exc
        except StorageError as exc:
            _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

        runner = SuiteRunner()
        started_at = datetime.now(UTC)
        try:
            execution_result = asyncio.run(
                runner.run(
                    suite,
                    fail_fast=fail_fast,
                    strict_capabilities=strict_capabilities,
                )
            )
        except Exception as exc:
            leaves = _flatten_exceptions(exc)
            for leaf in leaves:
                label, _ = _classify_exception(leaf)
                sanitized = sanitize_error_message(str(leaf))
                _stderr.print(f"[bold red]{label}:[/bold red] {escape(sanitized)}")
            raise typer.Exit(code=int(_exit_code_for_exceptions(leaves))) from exc
        finished_at = datetime.now(UTC)

        git_commit, git_branch = detect_git_metadata(path.parent)
        if ci_env is not None:
            if git_commit is None or git_commit == "HEAD":
                git_commit = ci_env.commit_sha
            if git_branch is None or git_branch == "HEAD":
                git_branch = ci_env.branch
        metadata = RunMetadata(
            started_at=started_at,
            finished_at=finished_at,
            suite_hash=suite_hash,
            suite_signature=suite_signature,
            baseline_run_id=baseline_record.id if baseline_record is not None else None,
            git_commit=git_commit,
            git_branch=git_branch,
            store_responses=store_responses,
        )

        try:
            run_record = repo.save_run(execution_result, metadata)
        except StorageError as exc:
            _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc
    finally:
        db_manager.dispose()

    comparison: ComparisonResult | None = None
    if baseline_record is not None:
        comparison = compare_runs(
            run_record,
            baseline_record,
            score_drop_threshold=score_drop_threshold,
        )

    _render_summary_table(execution_result)
    _stdout.print(f"Run ID: [cyan]{escape(run_record.id)}[/cyan]")
    if comparison is not None:
        _render_comparison_summary(comparison)

    if any(p is not None for p in (report_dir, json_path, html_path, junit_path)):
        try:
            reports = ReportGenerator().generate(
                run_record,
                comparison=comparison,
                report_dir=report_dir,
                json_path=json_path,
                html_path=html_path,
                junit_path=junit_path,
                strict_flaky=strict_flaky,
            )
        except PromptGuardError as exc:
            _stderr.print(f"[bold red]Report error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc
        _print_generated_reports(reports)

    if ci_env is not None:
        if ci_env.provider == "github":
            ci_warnings = emit_github_integration(
                run_record,
                comparison,
                ci_env,
                strict_flaky=strict_flaky,
                stream=sys.stdout,
            )
        else:
            summary_target = (
                ci_summary
                if ci_summary is not None
                else (
                    report_dir / "ci-summary.md"
                    if report_dir is not None
                    else Path(".promptguard/reports/ci-summary.md")
                )
            )
            ci_warnings = emit_gitlab_integration(
                run_record,
                comparison,
                ci_env,
                summary_target,
                strict_flaky=strict_flaky,
            )
        for warning in ci_warnings:
            _stderr.print(f"[yellow]CI warning:[/yellow] {escape(warning)}")

    exit_code = determine_exit_code(
        execution_result,
        strict_flaky=strict_flaky,
        comparison=comparison,
    )
    raise typer.Exit(code=int(exit_code))


@app.command()
def history(
    db: Annotated[
        Path | None,
        typer.Option("--db", help="Path to SQLite database file (default: PROMPTGUARD_DB)."),
    ] = None,
    suite: Annotated[
        str | None,
        typer.Option("--suite", help="Filter runs by suite name."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, help="Maximum number of runs to display."),
    ] = 20,
    offset: Annotated[
        int,
        typer.Option("--offset", min=0, help="Number of newest runs to skip."),
    ] = 0,
) -> None:
    """List persisted PromptGuard runs from the local SQLite database."""
    with _open_existing_db_or_exit(db) as db_manager:
        repo = RunRepository(db_manager)
        try:
            runs = repo.list_runs(suite_name=suite, limit=limit, offset=offset)
            total = repo.count_runs(suite_name=suite)
        except StorageError as exc:
            _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

    table = Table(title=f"Run History (showing {len(runs)} of {total})")
    table.add_column("Run ID", style="cyan")
    table.add_column("Suite")
    table.add_column("Started (UTC)")
    table.add_column("Pass Rate", justify="right")
    table.add_column("Avg Score", justify="right")
    table.add_column("P/F/Fl/E/S", justify="right")
    table.add_column("Duration (ms)", justify="right")
    table.add_column("Aborted")

    for r in runs:
        counts = (
            f"{r.passed_count}/{r.failed_count}/{r.flaky_count}/"
            f"{r.error_count}/{r.skipped_count}"
        )
        table.add_row(
            escape(r.id),
            escape(r.suite_name),
            r.started_at.strftime("%Y-%m-%d %H:%M:%S"),
            f"{r.pass_rate * 100:.1f}%",
            f"{r.average_score:.3f}",
            counts,
            f"{r.duration_ms:.1f}",
            "yes" if r.aborted else "no",
        )

    _stdout.print(table)
    raise typer.Exit(code=int(ExitCode.SUCCESS))


@app.command()
def compare(
    current_run_id: Annotated[
        str,
        typer.Argument(help="Run ID of the current run."),
    ],
    baseline_run_id: Annotated[
        str,
        typer.Argument(help="Run ID of the baseline run."),
    ],
    db: Annotated[
        Path | None,
        typer.Option("--db", help="Path to SQLite database file (default: PROMPTGUARD_DB)."),
    ] = None,
    force_baseline: Annotated[
        bool,
        typer.Option(
            "--force-baseline",
            help="Compare even if suite name or signature differs.",
        ),
    ] = False,
    score_drop_threshold: Annotated[
        float,
        typer.Option(
            "--score-drop-threshold",
            help="Maximum allowed average score drop before flagging a regression.",
        ),
    ] = 0.05,
) -> None:
    """Compare two persisted PromptGuard runs for deterministic regressions."""
    _validate_threshold_or_exit(score_drop_threshold)

    with _open_existing_db_or_exit(db) as db_manager:
        repo = RunRepository(db_manager)
        try:
            current = repo.get_run(current_run_id)
            baseline = repo.get_run(baseline_run_id)
        except StorageError as exc:
            _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

    if current is None:
        _stderr.print(
            f"[bold red]Configuration error:[/bold red] Run {escape(repr(current_run_id))} "
            "not found."
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))
    if baseline is None:
        _stderr.print(
            f"[bold red]Configuration error:[/bold red] Baseline run "
            f"{escape(repr(baseline_run_id))} not found."
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))

    comparison = compare_runs(
        current,
        baseline,
        score_drop_threshold=score_drop_threshold,
    )
    if not comparison.compatible and not force_baseline:
        _stderr.print(
            f"[bold red]Configuration error:[/bold red] "
            f"{escape(comparison.incompatibility_reason or 'Incompatible runs')} "
            "(pass --force-baseline to override)."
        )
        raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))

    _render_comparison_summary(comparison)
    exit_code = (
        ExitCode.ASSERTION_FAILURE if comparison.regression_detected else ExitCode.SUCCESS
    )
    raise typer.Exit(code=int(exit_code))


@app.command()
def report(
    run_id: Annotated[
        str,
        typer.Argument(help="Run ID to generate reports for."),
    ],
    db: Annotated[
        Path | None,
        typer.Option("--db", help="Path to SQLite database file (default: PROMPTGUARD_DB)."),
    ] = None,
    baseline: Annotated[
        str | None,
        typer.Option("--baseline", help="Optional baseline: auto, <run_id>, or none."),
    ] = None,
    force_baseline: Annotated[
        bool,
        typer.Option(
            "--force-baseline",
            help="Allow comparing against an incompatible baseline run.",
        ),
    ] = False,
    score_drop_threshold: Annotated[
        float,
        typer.Option(
            "--score-drop-threshold",
            help="Maximum allowed average score drop before flagging a regression.",
        ),
    ] = 0.05,
    report_dir: Annotated[
        Path | None,
        typer.Option("--report-dir", help="Directory to write report.json, .html, and .junit.xml."),
    ] = None,
    json_path: Annotated[
        Path | None,
        typer.Option("--json", help="Write JSON report to this file path."),
    ] = None,
    html_path: Annotated[
        Path | None,
        typer.Option("--html", help="Write HTML report to this file path."),
    ] = None,
    junit_path: Annotated[
        Path | None,
        typer.Option("--junit", help="Write JUnit XML report to this file path."),
    ] = None,
    strict_flaky: Annotated[
        bool,
        typer.Option("--strict-flaky", help="Mark FLAKY tests as failures in JUnit XML."),
    ] = False,
) -> None:
    """Regenerate JSON, HTML, and JUnit XML reports from a persisted run."""
    _validate_threshold_or_exit(score_drop_threshold)

    if all(p is None for p in (report_dir, json_path, html_path, junit_path)):
        report_dir = Path(".promptguard/reports") / run_id

    with _open_existing_db_or_exit(db) as db_manager:
        repo = RunRepository(db_manager)
        try:
            run_record = repo.get_run(run_id)
        except StorageError as exc:
            _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
            raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

        if run_record is None:
            _stderr.print(
                f"[bold red]Configuration error:[/bold red] Run {escape(repr(run_id))} not found."
            )
            raise typer.Exit(code=int(ExitCode.CONFIG_ERROR))

        baseline_record: RunRecord | None = None
        if baseline is not None:
            try:
                baseline_record = repo.resolve_baseline(
                    suite_name=run_record.suite_name,
                    suite_signature=run_record.suite_signature,
                    baseline=baseline,
                    force=force_baseline,
                    exclude_run_id=run_record.id,
                    before_started_at=run_record.started_at,
                )
            except ConfigurationError as exc:
                _stderr.print(f"[bold red]Configuration error:[/bold red] {escape(str(exc))}")
                raise typer.Exit(code=int(ExitCode.CONFIG_ERROR)) from exc
            except StorageError as exc:
                _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
                raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc
        elif run_record.baseline_run_id is not None:
            try:
                baseline_record = repo.get_run(run_record.baseline_run_id)
            except StorageError as exc:
                _stderr.print(f"[bold red]Storage error:[/bold red] {escape(str(exc))}")
                raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

    comparison: ComparisonResult | None = None
    if baseline_record is not None:
        comparison = compare_runs(
            run_record,
            baseline_record,
            score_drop_threshold=score_drop_threshold,
        )

    try:
        reports = ReportGenerator().generate(
            run_record,
            comparison=comparison,
            report_dir=report_dir,
            json_path=json_path,
            html_path=html_path,
            junit_path=junit_path,
            strict_flaky=strict_flaky,
        )
    except PromptGuardError as exc:
        _stderr.print(f"[bold red]Report error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=int(ExitCode.INTERNAL_ERROR)) from exc

    _print_generated_reports(reports)
    raise typer.Exit(code=int(ExitCode.SUCCESS))
