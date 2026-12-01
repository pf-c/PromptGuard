"""Unit tests for configuration models, YAML loading, and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from promptguard.config import (
    FlakyConfig,
    GenerationParams,
    ProviderConfig,
    TestCaseConfig,
    TestDefaultsConfig,
    TestSuiteConfig,
)
from promptguard.core.loader import load_suite
from promptguard.core.models import resolve_execution_config
from promptguard.exceptions import SuiteLoadError, SuiteValidationError


def _write_yaml(tmp_path: Path, content: str, name: str = "suite.yaml") -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


def test_load_valid_suite_with_all_14_assertions(tmp_path: Path) -> None:
    """All 14 discriminated-union assertion variants validate cleanly."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "full-assertion-suite"
description: "Covers all 14 assertion types"
defaults:
  timeout: 15.0
  max_retries: 2
  parameters:
    temperature: 0.2
    max_tokens: 256
providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "all-assertions"
    prompt:
      - role: "system"
        content: "You are a helpful assistant."
      - role: "user"
        content: "Return JSON."
    providers: ["openai-mini"]
    assertions:
      - type: "exact_match"
        value: "ok"
        case_sensitive: false
      - type: "contains"
        value: "Support"
        critical: true
      - type: "contains_all"
        values: ["a", "b"]
      - type: "contains_any"
        values: ["x", "y"]
      - type: "contains_none"
        values: ["forbidden"]
      - type: "regex"
        pattern: "^[a-z]+$"
      - type: "regex_not"
        pattern: "error"
      - type: "json_schema"
        schema_def:
          type: "object"
          required: ["status"]
          properties:
            status:
              type: "string"
      - type: "json_path_exists"
        path: "$.items[0].name"
      - type: "valid_json"
      - type: "min_length"
        limit: 1
      - type: "max_length"
        limit: 500
      - type: "numeric_range"
        min_value: 0.0
        max_value: 100.0
      - type: "numeric_equals"
        value: 42.0
        tolerance: 0.5
""",
    )
    result = load_suite(suite_file)
    assert result.suite.name == "full-assertion-suite"
    assert len(result.suite.tests[0].assertions) == 14
    assert result.warnings == []


def test_duplicate_yaml_keys_raise_load_error(tmp_path: Path) -> None:
    """Duplicate keys in YAML mappings are rejected at load time."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "dup-test"
name: "dup-test-2"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "Hi"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
""",
    )
    with pytest.raises(SuiteLoadError, match="duplicate key"):
        load_suite(suite_file)


def test_missing_file_raises_load_error(tmp_path: Path) -> None:
    """Missing suite file raises SuiteLoadError."""
    with pytest.raises(SuiteLoadError, match="Failed to read"):
        load_suite(tmp_path / "does-not-exist.yaml")


def test_non_mapping_root_raises_load_error(tmp_path: Path) -> None:
    """Top-level YAML list instead of mapping raises SuiteLoadError."""
    suite_file = _write_yaml(tmp_path, "- item1\n- item2\n")
    with pytest.raises(SuiteLoadError, match="YAML mapping"):
        load_suite(suite_file)


def test_extra_fields_forbidden_on_models_and_assertions(tmp_path: Path) -> None:
    """Unknown fields on suite or assertion models raise SuiteValidationError with field path."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "extra-field-suite"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["p1"]
    assertions:
      - type: "max_length"
        limit: 100
        unknown_key: true
""",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(suite_file)

    locations = [issue.location for issue in exc_info.value.issues]
    assert any("tests[0].assertions[0]" in loc and "unknown_key" in loc for loc in locations)


@pytest.mark.parametrize(
    ("assertion_yaml", "expected_fragment"),
    [
        ("- type: 'regex'\n        pattern: '[unclosed'", "Invalid regular expression"),
        ("- type: 'regex_not'\n        pattern: '(?P<bad'", "Invalid regular expression"),
        (
            "- type: 'json_schema'\n        schema_def:\n          type: 12345",
            "Invalid JSON Schema",
        ),
        ("- type: 'json_path_exists'\n        path: 'no_dollar_sign'", "must start with"),
        ("- type: 'json_path_exists'\n        path: '$.items[]'", "Empty bracket"),
        ("- type: 'numeric_range'", "At least one of 'min_value' or 'max_value'"),
        (
            "- type: 'numeric_range'\n        min_value: 10\n        max_value: 5",
            "must not exceed",
        ),
    ],
)
def test_invalid_assertion_configs_fail_validation(
    tmp_path: Path,
    assertion_yaml: str,
    expected_fragment: str,
) -> None:
    """Invalid regex, JSON Schema, JSONPath, or numeric range fails at load time."""
    suite_file = _write_yaml(
        tmp_path,
        f"""
version: "1"
name: "invalid-assertion"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["p1"]
    assertions:
      {assertion_yaml}
""",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(suite_file)
    assert any(expected_fragment in issue.message for issue in exc_info.value.issues)


def test_unknown_provider_reference_fails_validation(tmp_path: Path) -> None:
    """Referencing an undeclared provider ID fails referential integrity."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "bad-ref"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["missing-provider"]
    assertions:
      - type: "valid_json"
""",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(suite_file)
    assert any("missing-provider" in issue.message for issue in exc_info.value.issues)


def test_flaky_threshold_invariant() -> None:
    """pass_threshold exceeding max_attempts raises ValidationError."""
    with pytest.raises(ValueError, match="pass_threshold"):
        FlakyConfig(enabled=True, max_attempts=2, pass_threshold=3)


def test_bool_rejected_for_numeric_fields() -> None:
    """Booleans are rejected where integers or floats are expected."""
    with pytest.raises(ValueError, match="Boolean value"):
        GenerationParams(max_tokens=True)


def test_hierarchical_parameter_merge_precedence() -> None:
    """Field-level precedence: test_case > provider > defaults."""
    defaults = TestDefaultsConfig(
        timeout=45.0,
        max_retries=3,
        flaky=FlakyConfig(enabled=True, max_attempts=4, pass_threshold=3),
        parameters=GenerationParams(temperature=0.7, max_tokens=500, seed=1, top_p=0.9),
        providers=["p1"],
    )
    provider = ProviderConfig(
        id="p1",
        provider="openai",
        model="gpt-4o-mini",
        parameters=GenerationParams(temperature=0.3, max_tokens=200),
    )
    test_case = TestCaseConfig(
        id="t1",
        prompt="Hello",
        assertions=[{"type": "valid_json"}],  # type: ignore[list-item]
        parameters=GenerationParams(temperature=0.0),
    )
    suite = TestSuiteConfig(
        version="1",
        name="merge-test",
        defaults=defaults,
        providers=[provider],
        tests=[test_case],
    )

    resolved = resolve_execution_config(suite, test_case, provider)
    assert resolved.timeout == 45.0
    assert resolved.max_retries == 3
    assert resolved.flaky.max_attempts == 4
    assert resolved.parameters.temperature == 0.0  # from test_case
    assert resolved.parameters.max_tokens == 200  # from provider
    assert resolved.parameters.seed == 1  # from defaults
    assert resolved.parameters.top_p == 0.9  # from defaults


def test_anthropic_seed_emits_warning_and_high_temp_errors(tmp_path: Path) -> None:
    """Provider capability checks warn on unsupported seed and error on out-of-range temp."""
    warn_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "anthropic-seed-warn"
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-haiku-20241022"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    parameters:
      seed: 42
    assertions:
      - type: "valid_json"
""",
        name="warn.yaml",
    )
    result = load_suite(warn_suite)
    assert len(result.warnings) == 1
    assert "seed" in result.warnings[0].message

    err_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "anthropic-temp-err"
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-haiku-20241022"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    parameters:
      temperature: 1.5
    assertions:
      - type: "valid_json"
""",
        name="err.yaml",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(err_suite)
    assert any("Temperature 1.5" in issue.message for issue in exc_info.value.issues)


def test_defaults_providers_inherited_by_test_case(tmp_path: Path) -> None:
    """Test case omitting providers inherits suite.defaults.providers."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "default-providers"
defaults:
  providers: ["p1"]
providers:
  - id: "p1"
    provider: "gemini"
    model: "gemini-2.5-flash"
tests:
  - id: "t1"
    prompt: "Hello"
    assertions:
      - type: "contains"
        value: "Hi"
""",
    )
    result = load_suite(suite_file)
    assert result.suite.tests[0].providers is None
    assert result.suite.defaults is not None
    assert result.suite.defaults.providers == ["p1"]


def test_unhashable_mapping_key_raises_suite_load_error(tmp_path: Path) -> None:
    """YAML mapping with unhashable sequence/mapping key raises SuiteLoadError."""
    suite_file = _write_yaml(tmp_path, "{ [1, 2]: val }", name="unhashable.yaml")
    with pytest.raises(SuiteLoadError, match="Invalid YAML"):
        load_suite(suite_file)


def test_non_utf8_file_raises_suite_load_error(tmp_path: Path) -> None:
    """Non-UTF-8 binary suite file raises SuiteLoadError."""
    bad_file = tmp_path / "bad_encoding.yaml"
    bad_file.write_bytes(b"\xff\xfe\x00\x00\x12\x34")
    with pytest.raises(SuiteLoadError, match="Failed to read"):
        load_suite(bad_file)


def test_yaml_syntax_error_raises_suite_load_error(tmp_path: Path) -> None:
    """Malformed YAML syntax raises SuiteLoadError."""
    syntax_err_file = _write_yaml(tmp_path, "version: '1'\n  invalid: indent:", name="syntax.yaml")
    with pytest.raises(SuiteLoadError, match="Invalid YAML"):
        load_suite(syntax_err_file)


def test_json_schema_non_string_schema_raises_validation_error(tmp_path: Path) -> None:
    """JsonSchemaAssertion with non-string $schema raises SuiteValidationError."""
    suite_file = _write_yaml(
        tmp_path,
        """
version: "1"
name: "bad-json-schema"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "Hi"
    providers: ["p1"]
    assertions:
      - type: "json_schema"
        schema_def:
          "$schema": 12345
          type: "string"
""",
        name="bad_schema.yaml",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(suite_file)
    assert any(
        "must be a string" in issue.message or "Invalid JSON Schema" in issue.message
        for issue in exc_info.value.issues
    )


def test_strict_float_rejects_nan_and_inf(tmp_path: Path) -> None:
    """StrictFloat rejects NaN, Inf, and booleans."""
    for bad_val in [".nan", ".inf", "-.inf"]:
        suite_file = _write_yaml(
            tmp_path,
            f"""
version: "1"
name: "nan-suite"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "Hi"
    providers: ["p1"]
    assertions:
      - type: "numeric_range"
        min_value: {bad_val}
""",
            name=f"test_{bad_val}.yaml",
        )
        with pytest.raises(SuiteValidationError) as exc_info:
            load_suite(suite_file)
        assert any("NaN/Inf" in issue.message for issue in exc_info.value.issues)


def test_strict_float_rejects_bool() -> None:
    """StrictFloat rejects boolean values."""
    from promptguard.config import NumericEqualsAssertion

    with pytest.raises(ValueError, match="Boolean value"):
        NumericEqualsAssertion(type="numeric_equals", value=True)  # type: ignore[arg-type]


def test_capability_error_attribution_providers_and_defaults(tmp_path: Path) -> None:
    """Capability errors and warnings report correct location for provider and defaults layers."""
    # From provider parameters
    provider_seed_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "provider-seed-warn"
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
    parameters:
      seed: 99
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    assertions:
      - type: "valid_json"
""",
        name="p_seed.yaml",
    )
    res = load_suite(provider_seed_suite)
    assert len(res.warnings) == 1
    assert res.warnings[0].location == "providers[0].parameters.seed"

    # From defaults parameters
    defaults_seed_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "defaults-seed-warn"
defaults:
  parameters:
    seed: 123
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    assertions:
      - type: "valid_json"
""",
        name="def_seed.yaml",
    )
    res_def = load_suite(defaults_seed_suite)
    assert len(res_def.warnings) == 1
    assert res_def.warnings[0].location == "defaults.parameters.seed"

    # Temperature error from provider parameters
    provider_temp_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "provider-temp-err"
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
    parameters:
      temperature: 1.8
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    assertions:
      - type: "valid_json"
""",
        name="p_temp.yaml",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(provider_temp_suite)
    assert any(
        issue.location == "providers[0].parameters.temperature"
        for issue in exc_info.value.issues
    )

    # Temperature error from defaults parameters
    defaults_temp_suite = _write_yaml(
        tmp_path,
        """
version: "1"
name: "defaults-temp-err"
defaults:
  parameters:
    temperature: 1.9
providers:
  - id: "claude"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
tests:
  - id: "t1"
    prompt: "Hello"
    providers: ["claude"]
    assertions:
      - type: "valid_json"
""",
        name="def_temp.yaml",
    )
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(defaults_temp_suite)
    assert any(
        issue.location == "defaults.parameters.temperature"
        for issue in exc_info.value.issues
    )


def test_validate_integrity_branches(tmp_path: Path) -> None:
    """All 4 remaining branches in TestSuiteConfig._validate_integrity raise ValueError."""
    # 1. Duplicate provider ID
    dup_prov = """
version: "1"
name: "dup-prov"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
  - id: "p1"
    provider: "anthropic"
    model: "claude-3-5-sonnet"
tests:
  - id: "t1"
    prompt: "hi"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, dup_prov, name="dup_p.yaml"))
    assert any("Duplicate provider id 'p1'" in issue.message for issue in exc_info.value.issues)

    # 2. Unknown provider id in defaults.providers
    bad_def_prov = """
version: "1"
name: "bad-def-prov"
defaults:
  providers: ["missing-p"]
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "hi"
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, bad_def_prov, name="bad_def_p.yaml"))
    assert any(
        "Unknown provider id 'missing-p' in defaults.providers" in issue.message
        for issue in exc_info.value.issues
    )

    # 3. Duplicate test id
    dup_test = """
version: "1"
name: "dup-test"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "hi"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
  - id: "t1"
    prompt: "hello"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, dup_test, name="dup_t.yaml"))
    assert any("Duplicate test id 't1'" in issue.message for issue in exc_info.value.issues)

    # 4. Test omits providers when defaults.providers is not set
    no_prov = """
version: "1"
name: "no-prov"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "hi"
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, no_prov, name="no_p.yaml"))
    assert any(
        "must specify 'providers' when 'defaults.providers' is not set" in issue.message
        for issue in exc_info.value.issues
    )


def test_validate_prompt_error_branches(tmp_path: Path) -> None:
    """TestCaseConfig._validate_prompt rejects whitespace-only string and empty list."""
    ws_prompt = """
version: "1"
name: "ws-prompt"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "   "
    providers: ["p1"]
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, ws_prompt, name="ws_p.yaml"))
    assert any(
        "must not be empty or whitespace-only" in issue.message
        for issue in exc_info.value.issues
    )

    empty_list_prompt = """
version: "1"
name: "empty-list-prompt"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: []
    providers: ["p1"]
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, empty_list_prompt, name="empty_l_p.yaml"))
    assert any("message list must not be empty" in issue.message for issue in exc_info.value.issues)


def test_resolve_execution_config_fallbacks_and_overrides() -> None:
    """resolve_execution_config properly falls back when defaults is None or fields are omitted."""
    from promptguard.core.models import (
        DEFAULT_MAX_RETRIES,
        DEFAULT_TIMEOUT_SECONDS,
    )

    test_case = TestCaseConfig(
        id="t1",
        prompt="Hi",
        providers=["p1"],
        assertions=[{"type": "valid_json"}],  # type: ignore[list-item]
        flaky=FlakyConfig(enabled=True, max_attempts=5, pass_threshold=4),
    )
    provider = ProviderConfig(
        id="p1",
        provider="openai",
        model="gpt-4o",
    )
    suite = TestSuiteConfig(
        version="1",
        name="no-defaults-suite",
        defaults=None,
        providers=[provider],
        tests=[test_case],
    )

    resolved = resolve_execution_config(suite, test_case, provider)
    assert resolved.timeout == DEFAULT_TIMEOUT_SECONDS
    assert resolved.max_retries == DEFAULT_MAX_RETRIES
    assert resolved.flaky.enabled is True
    assert resolved.flaky.max_attempts == 5
    assert resolved.flaky.pass_threshold == 4
    assert resolved.parameters.temperature is None


def test_duplicate_provider_ids_in_defaults_and_test_providers_rejected(tmp_path: Path) -> None:
    """Duplicate provider IDs in defaults.providers or test.providers fail validation."""
    dup_defaults_yaml = """
version: "1"
name: "dup-defaults-providers"
defaults:
  providers: ["p1", "p1"]
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "hi"
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, dup_defaults_yaml, name="dup_defaults_p.yaml"))
    assert any(
        issue.location == "defaults.providers"
        and "Duplicate provider id 'p1'" in issue.message
        for issue in exc_info.value.issues
    )

    dup_test_yaml = """
version: "1"
name: "dup-test-providers"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o"
tests:
  - id: "t1"
    prompt: "hi"
    providers: ["p1", "p1"]
    assertions:
      - type: "valid_json"
"""
    with pytest.raises(SuiteValidationError) as exc_info:
        load_suite(_write_yaml(tmp_path, dup_test_yaml, name="dup_test_p.yaml"))
    assert any(
        issue.location == "tests[0].providers"
        and "Duplicate provider id 'p1'" in issue.message
        for issue in exc_info.value.issues
    )
