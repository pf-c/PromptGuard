"""Configuration models, assertion schemas, and parameter resolution."""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal

import jsonschema
import jsonschema.exceptions
import jsonschema.validators
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


def _reject_bool(value: Any) -> Any:
    """Reject boolean values where numeric types are expected."""
    if isinstance(value, bool):
        raise ValueError("Boolean value is not valid for a numeric field")
    return value


def _reject_non_finite_or_bool(value: Any) -> Any:
    """Reject boolean values and non-finite floats (NaN/Inf) for numeric fields."""
    if isinstance(value, bool):
        raise ValueError("Boolean value is not valid for a numeric field")
    try:
        f = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(f):
        raise ValueError("Non-finite float (NaN/Inf) is not allowed")
    return value


StrictFloat = Annotated[float, BeforeValidator(_reject_non_finite_or_bool)]
StrictInt = Annotated[int, BeforeValidator(_reject_bool)]

ProviderName = Literal["openai", "anthropic", "gemini"]
AssertionSeverity = Literal["error", "warning", "info"]
MessageRole = Literal["system", "user", "assistant"]


def _validate_jsonpath(path: str) -> str:
    """Validate that a string is a syntactically well-formed JSONPath expression."""
    if not path or not path.startswith("$"):
        raise ValueError("JSONPath expression must start with '$'")

    idx = 1
    length = len(path)
    while idx < length:
        ch = path[idx]
        if ch == ".":
            if idx + 1 >= length:
                raise ValueError("JSONPath expression cannot end with '.'")
            if path[idx + 1] == ".":
                idx += 2
                if idx >= length:
                    raise ValueError("JSONPath expression cannot end with '..'")
                if path[idx] == "[":
                    continue
                if path[idx] == "*":
                    idx += 1
                    continue
                ident_start = idx
                while idx < length and path[idx] not in ".[":
                    if path[idx].isspace():
                        raise ValueError("Unexpected whitespace in JSONPath segment")
                    idx += 1
                if idx == ident_start:
                    raise ValueError("Expected property name after '..' in JSONPath")
            else:
                idx += 1
                if path[idx] == "*":
                    idx += 1
                    continue
                if path[idx] in ".[":
                    raise ValueError("Unexpected '.' or '[' after '.' in JSONPath")
                ident_start = idx
                while idx < length and path[idx] not in ".[":
                    if path[idx].isspace():
                        raise ValueError("Unexpected whitespace in JSONPath segment")
                    idx += 1
                if idx == ident_start:
                    raise ValueError("Expected property name after '.' in JSONPath")
        elif ch == "[":
            idx = _consume_bracket_segment(path, idx)
        else:
            raise ValueError(f"Unexpected character {ch!r} at position {idx} in JSONPath")

    return path


_RE_JSONPATH_INDEX = re.compile(r"^-?\d+$")


def _is_single_quoted_key(inner: str) -> bool:
    """Return True if inner is a single quoted string literal with no trailing tokens."""
    if len(inner) < 2 or inner[0] not in ("'", '"'):
        return False
    quote_char = inner[0]
    idx = 1
    last = len(inner) - 1
    while idx < last:
        ch = inner[idx]
        if ch == "\\":
            if idx + 1 >= last:
                return False
            idx += 2
            continue
        if ch == quote_char:
            return False
        idx += 1
    return idx == last and inner[last] == quote_char


def _consume_bracket_segment(path: str, start: int) -> int:
    """Consume a '[...]' JSONPath segment and return the index after ']'."""
    idx = start + 1
    length = len(path)
    depth = 1
    quote: str | None = None
    content_chars = 0

    while idx < length and depth > 0:
        ch = path[idx]
        if quote is not None:
            if ch == "\\" and idx + 1 < length:
                idx += 2
                content_chars += 2
                continue
            if ch == quote:
                quote = None
            idx += 1
            content_chars += 1
            continue

        if ch in ("'", '"'):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                if content_chars == 0:
                    raise ValueError("Empty bracket expression '[]' in JSONPath")
                inner = path[start + 1 : idx].strip()
                if not inner:
                    raise ValueError("Empty bracket expression '[]' in JSONPath")
                if (
                    inner != "*"
                    and not _RE_JSONPATH_INDEX.match(inner)
                    and not _is_single_quoted_key(inner)
                ):
                    raise ValueError(
                        f"Unsupported JSONPath bracket expression '[{inner}]'"
                    )
                return idx + 1
        idx += 1
        content_chars += 1

    raise ValueError("Unclosed '[' or quote in JSONPath expression")


class BaseAssertionConfig(BaseModel):
    """Common fields shared by all deterministic assertion configurations."""

    model_config = ConfigDict(extra="forbid")

    weight: StrictFloat = Field(default=1.0, ge=0.0)
    critical: bool = False
    severity: AssertionSeverity = "error"


class ExactMatchAssertion(BaseAssertionConfig):
    """Assert exact string equality with the model response."""

    type: Literal["exact_match"]
    value: str
    case_sensitive: bool = True


class ContainsAssertion(BaseAssertionConfig):
    """Assert the response contains a substring."""

    type: Literal["contains"]
    value: str
    case_sensitive: bool = True


class ContainsAllAssertion(BaseAssertionConfig):
    """Assert the response contains all listed substrings."""

    type: Literal["contains_all"]
    values: list[str] = Field(min_length=1)


class ContainsAnyAssertion(BaseAssertionConfig):
    """Assert the response contains at least one listed substring."""

    type: Literal["contains_any"]
    values: list[str] = Field(min_length=1)


class ContainsNoneAssertion(BaseAssertionConfig):
    """Assert the response contains none of the listed substrings."""

    type: Literal["contains_none"]
    values: list[str] = Field(min_length=1)


class RegexAssertion(BaseAssertionConfig):
    """Assert the response matches a regular expression."""

    type: Literal["regex"]
    pattern: str

    @model_validator(mode="after")
    def _validate_regex(self) -> RegexAssertion:
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regular expression {self.pattern!r}: {exc}") from exc
        return self


class RegexNotAssertion(BaseAssertionConfig):
    """Assert the response does not match a regular expression."""

    type: Literal["regex_not"]
    pattern: str

    @model_validator(mode="after")
    def _validate_regex(self) -> RegexNotAssertion:
        try:
            re.compile(self.pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regular expression {self.pattern!r}: {exc}") from exc
        return self


class JsonSchemaAssertion(BaseAssertionConfig):
    """Assert the JSON response conforms to a JSON Schema."""

    type: Literal["json_schema"]
    schema_def: dict[str, Any]

    @model_validator(mode="after")
    def _validate_json_schema(self) -> JsonSchemaAssertion:
        schema_tag = self.schema_def.get("$schema")
        if schema_tag is not None and not isinstance(schema_tag, str):
            raise ValueError(
                f"JSON Schema '$schema' keyword must be a string, got {type(schema_tag).__name__}"
            )
        try:
            validator_cls = jsonschema.validators.validator_for(self.schema_def)
            validator_cls.check_schema(self.schema_def)
        except jsonschema.exceptions.SchemaError as exc:
            raise ValueError(f"Invalid JSON Schema: {exc.message}") from exc
        except (TypeError, AttributeError) as exc:
            raise ValueError(f"Invalid JSON Schema: {exc}") from exc
        return self


class JsonPathExistsAssertion(BaseAssertionConfig):
    """Assert a JSONPath expression resolves to at least one match."""

    type: Literal["json_path_exists"]
    path: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_path(self) -> JsonPathExistsAssertion:
        _validate_jsonpath(self.path)
        return self


class ValidJsonAssertion(BaseAssertionConfig):
    """Assert the response is valid JSON."""

    type: Literal["valid_json"]


class MinLengthAssertion(BaseAssertionConfig):
    """Assert minimum character length of the response."""

    type: Literal["min_length"]
    limit: StrictInt = Field(ge=0)


class MaxLengthAssertion(BaseAssertionConfig):
    """Assert maximum character length of the response."""

    type: Literal["max_length"]
    limit: StrictInt = Field(ge=0)


class NumericRangeAssertion(BaseAssertionConfig):
    """Assert a numeric response falls within inclusive bounds."""

    type: Literal["numeric_range"]
    min_value: StrictFloat | None = None
    max_value: StrictFloat | None = None

    @model_validator(mode="after")
    def _validate_bounds(self) -> NumericRangeAssertion:
        if self.min_value is None and self.max_value is None:
            raise ValueError("At least one of 'min_value' or 'max_value' must be provided")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value > self.max_value
        ):
            raise ValueError(
                f"'min_value' ({self.min_value}) must not exceed 'max_value' ({self.max_value})"
            )
        return self


class NumericEqualsAssertion(BaseAssertionConfig):
    """Assert a numeric response equals a target value within tolerance."""

    type: Literal["numeric_equals"]
    value: StrictFloat
    tolerance: StrictFloat = Field(default=0.0, ge=0.0)


AssertionConfig = Annotated[
    ExactMatchAssertion
    | ContainsAssertion
    | ContainsAllAssertion
    | ContainsAnyAssertion
    | ContainsNoneAssertion
    | RegexAssertion
    | RegexNotAssertion
    | JsonSchemaAssertion
    | JsonPathExistsAssertion
    | ValidJsonAssertion
    | MinLengthAssertion
    | MaxLengthAssertion
    | NumericRangeAssertion
    | NumericEqualsAssertion,
    Field(discriminator="type"),
]


class GenerationParams(BaseModel):
    """Model generation parameters."""

    model_config = ConfigDict(extra="forbid")

    temperature: StrictFloat | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: StrictInt | None = Field(default=None, gt=0)
    seed: StrictInt | None = None
    top_p: StrictFloat | None = Field(default=None, ge=0.0, le=1.0)


class FlakyConfig(BaseModel):
    """Configuration for flaky test retries after assertion failures."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    max_attempts: StrictInt = Field(default=3, ge=1)
    pass_threshold: StrictInt = Field(default=2, ge=1)

    @model_validator(mode="after")
    def _validate_threshold(self) -> FlakyConfig:
        if self.pass_threshold > self.max_attempts:
            raise ValueError(
                f"'pass_threshold' ({self.pass_threshold}) must not exceed "
                f"'max_attempts' ({self.max_attempts})"
            )
        return self


class RateLimitConfig(BaseModel):
    """Per-provider token-bucket rate limit configuration."""

    model_config = ConfigDict(extra="forbid")

    max_rate: StrictFloat = Field(ge=1.0)
    time_period: StrictFloat = Field(default=60.0, gt=0.0)


def _validate_unique_provider_ids(providers: list[str] | None) -> list[str] | None:
    """Reject duplicate provider IDs in a provider reference list."""
    if providers is None:
        return None
    seen: set[str] = set()
    for provider_id in providers:
        if provider_id in seen:
            raise ValueError(f"Duplicate provider id {provider_id!r}")
        seen.add(provider_id)
    return providers


class TestDefaultsConfig(BaseModel):
    """Suite-level default execution and generation settings."""

    model_config = ConfigDict(extra="forbid")

    timeout: StrictFloat | None = Field(default=None, gt=0.0)
    max_retries: StrictInt | None = Field(default=None, ge=0)
    concurrency: StrictInt | None = Field(default=None, ge=1)
    rate_limit: RateLimitConfig | None = None
    flaky: FlakyConfig | None = None
    parameters: GenerationParams | None = None
    providers: list[str] | None = Field(default=None, min_length=1)

    @field_validator("providers")
    @classmethod
    def _validate_unique_providers(cls, value: list[str] | None) -> list[str] | None:
        return _validate_unique_provider_ids(value)


class ProviderConfig(BaseModel):
    """Target provider and model definition."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    provider: ProviderName
    model: str = Field(min_length=1)
    api_key_env: str | None = Field(default=None, min_length=1)
    concurrency: StrictInt | None = Field(default=None, ge=1)
    rate_limit: RateLimitConfig | None = None
    parameters: GenerationParams | None = None


class MessageConfig(BaseModel):
    """Chat message entry for multi-turn test prompts."""

    model_config = ConfigDict(extra="forbid")

    role: MessageRole
    content: str = Field(min_length=1)


class TestCaseConfig(BaseModel):
    """Individual deterministic test case definition."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str | None = None
    tags: list[str] = Field(default_factory=list)
    prompt: str | list[MessageConfig]
    providers: list[str] | None = Field(default=None, min_length=1)
    assertions: list[AssertionConfig] = Field(min_length=1)
    flaky: FlakyConfig | None = None
    parameters: GenerationParams | None = None

    @field_validator("providers")
    @classmethod
    def _validate_unique_providers(cls, value: list[str] | None) -> list[str] | None:
        return _validate_unique_provider_ids(value)

    @model_validator(mode="after")
    def _validate_prompt(self) -> TestCaseConfig:
        if isinstance(self.prompt, str) and not self.prompt.strip():
            raise ValueError("'prompt' string must not be empty or whitespace-only")
        if isinstance(self.prompt, list) and len(self.prompt) == 0:
            raise ValueError("'prompt' message list must not be empty")
        return self


class TestSuiteConfig(BaseModel):
    """Top-level YAML test suite configuration."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["1"]
    name: str = Field(min_length=1)
    description: str | None = None
    defaults: TestDefaultsConfig | None = None
    providers: list[ProviderConfig] = Field(min_length=1)
    tests: list[TestCaseConfig] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_integrity(self) -> TestSuiteConfig:
        seen_providers: set[str] = set()
        for provider in self.providers:
            if provider.id in seen_providers:
                raise ValueError(f"Duplicate provider id {provider.id!r}")
            seen_providers.add(provider.id)

        if self.defaults and self.defaults.providers is not None:
            for provider_id in self.defaults.providers:
                if provider_id not in seen_providers:
                    raise ValueError(
                        f"Unknown provider id {provider_id!r} in defaults.providers"
                    )

        seen_tests: set[str] = set()
        default_providers = self.defaults.providers if self.defaults else None
        for test in self.tests:
            if test.id in seen_tests:
                raise ValueError(f"Duplicate test id {test.id!r}")
            seen_tests.add(test.id)

            if test.providers is None and default_providers is None:
                raise ValueError(
                    f"Test {test.id!r} must specify 'providers' when 'defaults.providers' "
                    "is not set"
                )
            if test.providers is not None:
                for provider_id in test.providers:
                    if provider_id not in seen_providers:
                        raise ValueError(
                            f"Test {test.id!r} references unknown provider id {provider_id!r}"
                        )

        return self


def merge_generation_params(
    defaults: GenerationParams | None,
    provider: GenerationParams | None,
    test_case: GenerationParams | None,
) -> GenerationParams:
    """Merge generation parameters with precedence: test_case > provider > defaults."""
    merged: dict[str, Any] = {}
    for layer in (defaults, provider, test_case):
        if layer is None:
            continue
        for field_name in GenerationParams.model_fields:
            value = getattr(layer, field_name)
            if value is not None:
                merged[field_name] = value
    return GenerationParams(**merged)
