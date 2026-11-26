"""Unit tests for the PromptGuard CLI."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from promptguard.cli import app

runner = CliRunner()


def _write_suite(tmp_path: Path, content: str, name: str = "suite.yaml") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


VALID_SUITE_YAML = """
version: "1"
name: "cli-test-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "greeting-check"
    prompt: "Hello!"
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "Hello"
        critical: true
      - type: "max_length"
        limit: 300
"""

INVALID_SUITE_YAML = """
version: "1"
name: "cli-invalid-suite"
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "bad-check"
    prompt: "Hello!"
    providers: ["openai-mini"]
    assertions:
      - type: "contains"
        value: "Hello"
      - type: "max_length"
        limit: -5
"""


def test_cli_validate_valid_suite_exits_zero(tmp_path: Path) -> None:
    """`promptguard validate` exits 0 for a valid suite."""
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)
    result = runner.invoke(app, ["validate", str(suite_file)])
    assert result.exit_code == 0
    assert "Valid suite" in result.output
    assert "cli-test-suite" in result.output


def test_cli_validate_invalid_suite_exits_two(tmp_path: Path) -> None:
    """`promptguard validate` exits 2 and reports the field path on schema errors."""
    suite_file = _write_suite(tmp_path, INVALID_SUITE_YAML)
    result = runner.invoke(app, ["validate", str(suite_file)])
    assert result.exit_code == 2
    assert "tests[0].assertions[1]" in result.output
    assert "limit" in result.output


def test_cli_validate_missing_file_exits_two(tmp_path: Path) -> None:
    """`promptguard validate` exits 2 when the suite file does not exist."""
    result = runner.invoke(app, ["validate", str(tmp_path / "missing.yaml")])
    assert result.exit_code == 2
    assert "Configuration load error" in result.output


def test_cli_run_valid_suite_exits_three_in_phase_1(tmp_path: Path) -> None:
    """`promptguard run` validates upfront and exits 3 in Phase 1."""
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)
    result = runner.invoke(app, ["run", str(suite_file)])
    assert result.exit_code == 3
    assert "Phase 3" in result.output


def test_cli_run_invalid_suite_exits_two(tmp_path: Path) -> None:
    """`promptguard run` fails fast with exit code 2 when validation fails."""
    suite_file = _write_suite(tmp_path, INVALID_SUITE_YAML)
    result = runner.invoke(app, ["run", str(suite_file)])
    assert result.exit_code == 2


def test_cli_validate_prints_warnings_on_unsupported_params(tmp_path: Path) -> None:
    """`promptguard validate` prints capability warnings to stderr and still succeeds."""
    warn_suite = """
version: "1"
name: "cli-warn-suite"
providers:
  - id: "claude-test"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
    parameters:
      seed: 42
tests:
  - id: "seed-check"
    prompt: "Hello!"
    providers: ["claude-test"]
    assertions:
      - type: "valid_json"
"""
    suite_file = _write_suite(tmp_path, warn_suite)
    result = runner.invoke(app, ["validate", str(suite_file)])
    assert result.exit_code == 0
    assert "Warning" in result.output
    assert "providers[0].parameters.seed" in result.output
    assert "does not support 'seed'" in result.output


def test_cli_escapes_rich_markup_in_suite_name_and_diagnostics(tmp_path: Path) -> None:
    """Rich markup tags in suite names and diagnostics are escaped and not stripped/crash."""
    markup_suite = """
version: "1"
name: "suite [bold]with[/bold] markup and [/bad_tag]"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "Hello!"
    providers: ["p1"]
    assertions:
      - type: "exact_match"
        value: "test"
"""
    suite_file = _write_suite(tmp_path, markup_suite)
    result = runner.invoke(app, ["validate", str(suite_file)])
    assert result.exit_code == 0
    # Must preserve the exact brackets without crashing
    assert "[bold]with[/bold]" in result.output
    assert "[/bad_tag]" in result.output
