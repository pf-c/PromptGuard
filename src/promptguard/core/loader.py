"""YAML test-suite loading, duplicate-key detection, and schema validation."""

from __future__ import annotations

import collections.abc
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from yaml.constructor import ConstructorError

from promptguard.config import TestSuiteConfig
from promptguard.core.models import (
    PROVIDER_CAPABILITIES,
    SuiteLoadResult,
    resolve_execution_config,
)
from promptguard.exceptions import (
    SuiteLoadError,
    SuiteValidationError,
    ValidationIssue,
)


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, collections.abc.Hashable):
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found unhashable key {key!r}",
                key_node.start_mark,
            )
        if key in mapping:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def _format_location(loc: tuple[int | str, ...]) -> str:
    """Format a Pydantic error location tuple into a readable path."""
    if not loc:
        return "<root>"
    parts: list[str] = []
    for item in loc:
        if isinstance(item, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{item}]"
            else:
                parts.append(f"[{item}]")
        else:
            parts.append(str(item))
    return ".".join(parts)


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Read and parse a YAML file safely, rejecting duplicate keys."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SuiteLoadError(f"Failed to read suite file {str(path)!r}: {exc}") from exc

    try:
        data = yaml.load(raw_text, Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as exc:
        raise SuiteLoadError(f"Invalid YAML in {str(path)!r}: {exc}") from exc

    if not isinstance(data, dict):
        raise SuiteLoadError(
            f"Test suite root in {str(path)!r} must be a YAML mapping, got {type(data).__name__}"
        )

    return data


def _check_provider_capabilities(
    suite: TestSuiteConfig,
) -> tuple[list[ValidationIssue], list[ValidationIssue]]:
    """Validate resolved parameters against declared provider capabilities."""
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    provider_map = {p.id: (p_idx, p) for p_idx, p in enumerate(suite.providers)}
    default_providers = suite.defaults.providers if suite.defaults is not None else None

    seen_warning_keys: set[tuple[str, str]] = set()
    seen_error_keys: set[tuple[str, str]] = set()

    for test_idx, test in enumerate(suite.tests):
        target_provider_ids = test.providers if test.providers is not None else default_providers
        if target_provider_ids is None:
            continue

        for provider_id in target_provider_ids:
            p_idx, provider = provider_map[provider_id]
            caps = PROVIDER_CAPABILITIES[provider.provider]
            resolved = resolve_execution_config(suite, test, provider)
            params = resolved.parameters

            if params.seed is not None and not caps.supports_seed:
                if test.parameters is not None and test.parameters.seed is not None:
                    loc = f"tests[{test_idx}].parameters.seed"
                elif provider.parameters is not None and provider.parameters.seed is not None:
                    loc = f"providers[{p_idx}].parameters.seed"
                else:
                    loc = "defaults.parameters.seed"

                warn_key = (loc, provider.id)
                if warn_key not in seen_warning_keys:
                    seen_warning_keys.add(warn_key)
                    warnings.append(
                        ValidationIssue(
                            location=loc,
                            message=(
                                f"Provider {provider.provider!r} (id={provider.id!r}) does not "
                                "support 'seed'"
                            ),
                            error_type="unsupported_parameter",
                        )
                    )

            if params.temperature is not None and (
                params.temperature < caps.min_temperature
                or params.temperature > caps.max_temperature
            ):
                if test.parameters is not None and test.parameters.temperature is not None:
                    loc = f"tests[{test_idx}].parameters.temperature"
                elif (
                    provider.parameters is not None
                    and provider.parameters.temperature is not None
                ):
                    loc = f"providers[{p_idx}].parameters.temperature"
                else:
                    loc = "defaults.parameters.temperature"

                err_key = (loc, provider.id)
                if err_key not in seen_error_keys:
                    seen_error_keys.add(err_key)
                    errors.append(
                        ValidationIssue(
                            location=loc,
                            message=(
                                f"Temperature {params.temperature} is outside the supported range "
                                f"[{caps.min_temperature}, {caps.max_temperature}] for provider "
                                f"{provider.provider!r} (id={provider.id!r})"
                            ),
                            error_type="unsupported_parameter",
                        )
                    )

    return errors, warnings


def load_suite(path: Path) -> SuiteLoadResult:
    """Load, validate, and check provider compatibility for a YAML test suite."""
    raw_data = load_yaml_file(path)

    try:
        suite = TestSuiteConfig.model_validate(raw_data)
    except ValidationError as exc:
        issues = [
            ValidationIssue(
                location=_format_location(err["loc"]),
                message=err["msg"],
                error_type=err["type"],
            )
            for err in exc.errors()
        ]
        raise SuiteValidationError(
            f"Suite validation failed with {len(issues)} error(s)",
            issues=issues,
        ) from exc

    cap_errors, cap_warnings = _check_provider_capabilities(suite)
    if cap_errors:
        raise SuiteValidationError(
            f"Suite validation failed with {len(cap_errors)} provider compatibility error(s)",
            issues=cap_errors,
        )

    return SuiteLoadResult(suite=suite, warnings=cap_warnings)
