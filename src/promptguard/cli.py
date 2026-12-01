"""Command-line interface for PromptGuard."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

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
    SuiteLoadError,
    SuiteValidationError,
    sanitize_error_message,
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
) -> ExitCode:
    """Map a completed SuiteExecutionResult to the deterministic CLI ExitCode."""
    statuses = {item.status for item in execution_result.results}
    if "ERROR" in statuses:
        return ExitCode.PROVIDER_ERROR
    if "FAIL" in statuses:
        return ExitCode.ASSERTION_FAILURE
    if strict_flaky and "FLAKY" in statuses:
        return ExitCode.ASSERTION_FAILURE
    if execution_result.aborted:
        return ExitCode.PROVIDER_ERROR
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
) -> None:
    """Validate and execute a PromptGuard YAML test suite."""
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

    runner = SuiteRunner()
    try:
        execution_result = asyncio.run(
            runner.run(
                load_result.suite,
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

    _render_summary_table(execution_result)
    exit_code = determine_exit_code(execution_result, strict_flaky=strict_flaky)
    raise typer.Exit(code=int(exit_code))
