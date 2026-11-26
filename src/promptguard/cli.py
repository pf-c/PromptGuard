"""Command-line interface for PromptGuard."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape

from promptguard.core.loader import load_suite
from promptguard.core.models import ExitCode, SuiteLoadResult
from promptguard.exceptions import SuiteLoadError, SuiteValidationError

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


@app.command()
def run(
    path: Annotated[
        Path,
        typer.Argument(help="Path to the YAML test suite file."),
    ],
) -> None:
    """Validate and execute a PromptGuard YAML test suite."""
    result = _validate_or_exit(path)
    _print_warnings(result)

    _stderr.print(
        "[yellow]Execution engine is not yet available "
        "(scheduled for Phase 3).[/yellow]"
    )
    raise typer.Exit(code=int(ExitCode.PROVIDER_ERROR))
