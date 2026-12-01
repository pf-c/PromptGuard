"""JSON, JSON Schema, and JSONPath deterministic assertion evaluators."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal, NoReturn

import jsonschema
import jsonschema.exceptions
import jsonschema.validators

from promptguard.assertions.base import AssertionResult
from promptguard.config import (
    JsonPathExistsAssertion,
    JsonSchemaAssertion,
    ValidJsonAssertion,
    _validate_jsonpath,
)
from promptguard.exceptions import ConfigurationError


def _reject_nonfinite_constant(value: str) -> NoReturn:
    """Reject non-RFC 8259 JSON constants such as NaN and Infinity."""
    raise ValueError(f"Non-standard JSON constant {value!r} is not valid RFC 8259 JSON")


def _parse_strict_json(response_text: str) -> tuple[bool, Any, str | None]:
    """Parse response_text strictly as RFC 8259 JSON without stripping code fences."""
    try:
        parsed = json.loads(response_text, parse_constant=_reject_nonfinite_constant)
        return True, parsed, None
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        return False, None, f"Invalid JSON: {exc}"


@dataclass(frozen=True, slots=True)
class _PathStep:
    """A single parsed step in a JSONPath expression."""

    kind: Literal["key", "index", "wildcard"]
    value: str | int | None
    recursive: bool


def _unescape_quoted_key(raw: str) -> str:
    """Unescape a single- or double-quoted JSONPath bracket key."""
    quote_char = raw[0]
    inner = raw[1:-1]
    chars: list[str] = []
    idx = 0
    length = len(inner)
    while idx < length:
        ch = inner[idx]
        if ch == "\\" and idx + 1 < length:
            nxt = inner[idx + 1]
            if nxt in ("\\", "'", '"', "/"):
                chars.append(nxt)
            elif nxt == "n":
                chars.append("\n")
            elif nxt == "r":
                chars.append("\r")
            elif nxt == "t":
                chars.append("\t")
            elif nxt == "b":
                chars.append("\b")
            elif nxt == "f":
                chars.append("\f")
            else:
                chars.append(nxt)
            idx += 2
            continue
        if ch == quote_char:
            break
        chars.append(ch)
        idx += 1
    return "".join(chars)


def _parse_jsonpath(path: str) -> list[_PathStep]:
    """Parse a validated JSONPath expression into traversal steps."""
    try:
        _validate_jsonpath(path)
    except ValueError as exc:
        raise ConfigurationError(f"Malformed JSONPath {path!r}: {exc}") from exc

    steps: list[_PathStep] = []
    idx = 1  # skip leading '$'
    length = len(path)

    while idx < length:
        ch = path[idx]
        recursive = False
        if ch == ".":
            if idx + 1 < length and path[idx + 1] == ".":
                recursive = True
                idx += 2
            else:
                idx += 1

            if path[idx] == "*":
                steps.append(_PathStep(kind="wildcard", value=None, recursive=recursive))
                idx += 1
                continue
            if path[idx] == "[":
                # '..[...]' — parse the bracket segment below with recursive=True
                pass
            else:
                ident_start = idx
                while idx < length and path[idx] not in ".[":
                    idx += 1
                steps.append(
                    _PathStep(kind="key", value=path[ident_start:idx], recursive=recursive)
                )
                continue

        if path[idx] == "[":
            end = idx + 1
            quote: str | None = None
            while end < length:
                c = path[end]
                if quote is not None:
                    if c == "\\" and end + 1 < length:
                        end += 2
                        continue
                    if c == quote:
                        quote = None
                    end += 1
                    continue
                if c in ("'", '"'):
                    quote = c
                elif c == "]":
                    break
                end += 1

            inner = path[idx + 1 : end].strip()
            if inner == "*":
                steps.append(_PathStep(kind="wildcard", value=None, recursive=recursive))
            elif inner[0] in ("'", '"'):
                steps.append(
                    _PathStep(
                        kind="key",
                        value=_unescape_quoted_key(inner),
                        recursive=recursive,
                    )
                )
            else:
                steps.append(_PathStep(kind="index", value=int(inner), recursive=recursive))
            idx = end + 1

    return steps


def _iter_descendants(node: Any) -> list[Any]:
    """Return node followed by all nested dict values and list elements in pre-order."""
    collected: list[Any] = []
    stack: list[Any] = [node]
    while stack:
        current = stack.pop()
        collected.append(current)
        if isinstance(current, dict):
            stack.extend(reversed(list(current.values())))
        elif isinstance(current, list):
            stack.extend(reversed(current))
    return collected


def _apply_step(node: Any, step: _PathStep) -> list[Any]:
    """Apply a single non-recursive step to a JSON node."""
    if step.kind == "key":
        if isinstance(node, dict) and isinstance(step.value, str) and step.value in node:
            return [node[step.value]]
        return []
    if step.kind == "index":
        if (
            isinstance(node, list)
            and isinstance(step.value, int)
            and -len(node) <= step.value < len(node)
        ):
            return [node[step.value]]
        return []
    # wildcard
    if isinstance(node, dict):
        return list(node.values())
    if isinstance(node, list):
        return list(node)
    return []


def evaluate_jsonpath(data: Any, path: str) -> list[Any]:
    """Evaluate a JSONPath expression against parsed JSON data."""
    steps = _parse_jsonpath(path)
    current: list[Any] = [data]

    for step in steps:
        next_nodes: list[Any] = []
        for node in current:
            candidates = _iter_descendants(node) if step.recursive else [node]
            for candidate in candidates:
                next_nodes.extend(_apply_step(candidate, step))
        current = next_nodes

    return current


def evaluate_valid_json(config: ValidJsonAssertion, response_text: str) -> AssertionResult:
    """Assert the response is valid RFC 8259 JSON."""
    passed, _, error_msg = _parse_strict_json(response_text)

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected="valid JSON",
        actual=response_text,
        failure_reason=None if passed else error_msg,
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_json_schema(config: JsonSchemaAssertion, response_text: str) -> AssertionResult:
    """Assert the JSON response conforms to the configured JSON Schema."""
    ok, data, error_msg = _parse_strict_json(response_text)
    if not ok:
        return AssertionResult(
            assertion_type=config.type,
            passed=False,
            expected=config.schema_def,
            actual=response_text,
            failure_reason=error_msg,
            weight=config.weight,
            critical=config.critical,
            severity=config.severity,
        )

    validator_cls = jsonschema.validators.validator_for(config.schema_def)
    validator = validator_cls(config.schema_def)
    try:
        validator.validate(data)
        passed = True
        failure_reason = None
    except jsonschema.exceptions.ValidationError as exc:
        passed = False
        failure_reason = exc.message

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.schema_def,
        actual=response_text,
        failure_reason=failure_reason,
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )


def evaluate_json_path_exists(
    config: JsonPathExistsAssertion,
    response_text: str,
) -> AssertionResult:
    """Assert a JSONPath expression resolves to at least one match in the JSON response."""
    ok, data, error_msg = _parse_strict_json(response_text)
    if not ok:
        return AssertionResult(
            assertion_type=config.type,
            passed=False,
            expected=config.path,
            actual=response_text,
            failure_reason=error_msg,
            weight=config.weight,
            critical=config.critical,
            severity=config.severity,
        )

    matches = evaluate_jsonpath(data, config.path)
    passed = len(matches) > 0

    return AssertionResult(
        assertion_type=config.type,
        passed=passed,
        expected=config.path,
        actual=response_text,
        failure_reason=None if passed else f"JSONPath {config.path!r} matched no elements",
        weight=config.weight,
        critical=config.critical,
        severity=config.severity,
    )
