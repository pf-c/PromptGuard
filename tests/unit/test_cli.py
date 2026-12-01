"""Unit tests for the PromptGuard CLI."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from promptguard.cli import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate CLI tests from the repository's default .promptguard/promptguard.db and CI env."""
    monkeypatch.setenv("PROMPTGUARD_DB", str(tmp_path / "test-cli.db"))
    for var in ("GITHUB_ACTIONS", "GITLAB_CI", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(var, raising=False)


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


def test_cli_run_missing_api_key_exits_three(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """`promptguard run` validates upfront and exits 3 when provider credentials are missing."""
    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)
    result = runner.invoke(app, ["run", str(suite_file)])
    assert result.exit_code == 3
    assert "Provider error" in result.output


def test_cli_run_exit_codes_with_mocked_runner(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """`promptguard run` maps SuiteExecutionResult statuses to deterministic exit codes."""
    import pytest

    from promptguard.core.models import (
        AttemptRecord,
        EvaluationOutcome,
        SuiteExecutionResult,
        TestExecutionResult,
    )
    from promptguard.core.runner import SuiteRunner
    from promptguard.providers.base import NormalizedResponse, TokenUsage

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)

    def _make_result(status: str) -> SuiteExecutionResult:
        resp = NormalizedResponse(
            text="Hello!",
            provider="openai",
            model="gpt-4o-mini",
            usage=TokenUsage(input_tokens=5, output_tokens=5, total_tokens=10),
            latency_ms=12.0,
            request_id="req-1",
            finish_reason="stop",
        )
        attempt_status = "ERROR" if status == "ERROR" else ("FAIL" if status == "FAIL" else "PASS")
        attempt = AttemptRecord(
            attempt_number=1,
            api_attempts=1,
            status=attempt_status,  # type: ignore[arg-type]
            response=None if status == "ERROR" else resp,
            evaluation=None if status == "ERROR" else EvaluationOutcome(passed=(status != "FAIL")),
            error_type="ProviderServerError" if status == "ERROR" else None,
            error_message="boom" if status == "ERROR" else None,
            duration_ms=12.0,
        )
        return SuiteExecutionResult(
            suite_name="cli-test-suite",
            results=(
                TestExecutionResult(
                    test_id="greeting-check",
                    provider_id="openai-mini",
                    provider="openai",
                    model="gpt-4o-mini",
                    status=status,  # type: ignore[arg-type]
                    attempts=(attempt,),
                    final_response=None if status == "ERROR" else resp,
                    duration_ms=12.0,
                ),
            ),
            total_duration_ms=15.0,
        )

    for status, extra_args, expected_code in [
        ("PASS", [], 0),
        ("FAIL", [], 1),
        ("FLAKY", [], 0),
        ("FLAKY", ["--strict-flaky"], 1),
        ("ERROR", [], 3),
    ]:
        expected_result = _make_result(status)

        async def _fake_run(
            self: SuiteRunner,
            suite: object,
            *,
            _res: SuiteExecutionResult = expected_result,
            **kwargs: object,
        ) -> SuiteExecutionResult:
            del suite, kwargs
            return _res

        monkeypatch.setattr(SuiteRunner, "run", _fake_run)
        iter_db = tmp_path / f"{status}-{len(extra_args)}.db"
        result = runner.invoke(app, ["run", str(suite_file), "--db", str(iter_db), *extra_args])
        assert result.exit_code == expected_code
        assert "cli-test-suite" in result.output
        assert status in result.output


def test_cli_run_strict_capabilities_exits_two(tmp_path: Path) -> None:
    """`promptguard run --strict-capabilities` exits 2 on unsupported seed."""
    warn_suite = """
version: "1"
name: "cli-strict-suite"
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
    result = runner.invoke(app, ["run", str(suite_file), "--strict-capabilities"])
    assert result.exit_code == 2
    assert "Capability error" in result.output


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


def test_cli_validate_malformed_yaml_exits_two(tmp_path: Path) -> None:
    """`promptguard validate` exits 2 on invalid YAML syntax."""
    suite_file = _write_suite(tmp_path, "version: '1'\nname: [\n")
    result = runner.invoke(app, ["validate", str(suite_file)])
    assert result.exit_code == 2
    assert "Configuration load error" in result.output


def test_determine_exit_code_aborted_without_error_returns_provider_error() -> None:
    """Aborted runs with only PASS/SKIPPED results still return PROVIDER_ERROR (3)."""
    from promptguard.cli import determine_exit_code
    from promptguard.core.models import (
        AttemptRecord,
        EvaluationOutcome,
        ExitCode,
        SuiteExecutionResult,
        TestExecutionResult,
    )

    res = SuiteExecutionResult(
        suite_name="aborted-suite",
        results=(
            TestExecutionResult(
                test_id="t1",
                provider_id="p1",
                provider="openai",
                model="gpt-4o-mini",
                status="PASS",
                attempts=(
                    AttemptRecord(
                        attempt_number=1,
                        api_attempts=1,
                        status="PASS",
                        response=None,
                        evaluation=EvaluationOutcome(passed=True),
                        error_type=None,
                        error_message=None,
                        duration_ms=1.0,
                    ),
                ),
                final_response=None,
                duration_ms=1.0,
            ),
            TestExecutionResult(
                test_id="t2",
                provider_id="p1",
                provider="openai",
                model="gpt-4o-mini",
                status="SKIPPED",
                attempts=(),
                final_response=None,
                duration_ms=0.0,
            ),
        ),
        total_duration_ms=2.0,
        aborted=True,
    )
    assert determine_exit_code(res) == ExitCode.PROVIDER_ERROR


def test_cli_run_forwards_flags_to_suite_runner(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """`promptguard run` forwards --fail-fast and --strict-capabilities to SuiteRunner.run."""
    import pytest

    from promptguard.core.models import SuiteExecutionResult
    from promptguard.core.runner import SuiteRunner

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)
    seen_kwargs: list[dict[str, object]] = []

    async def _fake_run(
        self: SuiteRunner,
        suite: object,
        **kwargs: object,
    ) -> SuiteExecutionResult:
        del self, suite
        seen_kwargs.append(kwargs)
        return SuiteExecutionResult(suite_name="cli-test-suite", results=(), total_duration_ms=1.0)

    monkeypatch.setattr(SuiteRunner, "run", _fake_run)
    result = runner.invoke(
        app,
        ["run", str(suite_file), "--fail-fast", "--strict-capabilities"],
    )
    assert result.exit_code == 0
    assert seen_kwargs == [{"fail_fast": True, "strict_capabilities": True}]


def test_cli_run_unwraps_taskgroup_exception_group_and_sanitizes(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """TaskGroup ExceptionGroup routes to PromptGuard handlers, shows details, and sanitizes."""
    import pytest

    from promptguard.core.models import ExitCode
    from promptguard.core.runner import SuiteRunner
    from promptguard.exceptions import (
        ConfigurationError,
        PromptGuardError,
        ProviderAuthenticationError,
        ProviderUnsupportedCapabilityError,
    )

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)

    cases: list[tuple[Exception, ExitCode, str, str]] = [
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [ProviderUnsupportedCapabilityError("seed unsupported", provider="anthropic")],
            ),
            ExitCode.CONFIG_ERROR,
            "Capability error:",
            "seed unsupported",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [ProviderAuthenticationError("invalid credentials", provider="openai")],
            ),
            ExitCode.PROVIDER_ERROR,
            "Provider error:",
            "invalid credentials",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [ConfigurationError("bad suite option")],
            ),
            ExitCode.CONFIG_ERROR,
            "Configuration error:",
            "bad suite option",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [PromptGuardError("framework failure")],
            ),
            ExitCode.INTERNAL_ERROR,
            "PromptGuard error:",
            "framework failure",
        ),
        (
            ExceptionGroup(
                "unhandled errors in a TaskGroup",
                [
                    ExceptionGroup(
                        "nested",
                        [
                            RuntimeError(
                                "crash with sk-secret1234567890abcdef12345 "
                                "and Bearer tok_1234567890"
                            )
                        ],
                    )
                ],
            ),
            ExitCode.INTERNAL_ERROR,
            "Internal error:",
            "crash with [REDACTED]",
        ),
    ]

    for exc, expected_code, expected_label, expected_detail in cases:

        async def _raise(
            self: SuiteRunner,
            suite: object,
            *,
            _exc: Exception = exc,
            **kwargs: object,
        ) -> object:
            del self, suite, kwargs
            raise _exc

        monkeypatch.setattr(SuiteRunner, "run", _raise)
        res = runner.invoke(app, ["run", str(suite_file)])
        assert res.exit_code == int(expected_code)
        assert expected_label in res.output
        assert expected_detail in res.output
        assert "unhandled errors in a TaskGroup" not in res.output
        assert "sk-secret1234567890abcdef12345" not in res.output
        assert "tok_1234567890" not in res.output


def test_cli_run_unexpected_exception_sanitizes_secret(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    """Direct unexpected exceptions in `promptguard run` are sanitized before printing."""
    import pytest

    from promptguard.core.models import ExitCode
    from promptguard.core.runner import SuiteRunner

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    suite_file = _write_suite(tmp_path, VALID_SUITE_YAML)

    async def _raise(self: SuiteRunner, suite: object, **kwargs: object) -> object:
        del self, suite, kwargs
        raise RuntimeError("unexpected failure with sk-1234567890abcdefghij12345")

    monkeypatch.setattr(SuiteRunner, "run", _raise)
    res = runner.invoke(app, ["run", str(suite_file)])
    assert res.exit_code == int(ExitCode.INTERNAL_ERROR)
    assert "Internal error:" in res.output
    assert "[REDACTED]" in res.output
    assert "sk-1234567890abcdefghij12345" not in res.output
