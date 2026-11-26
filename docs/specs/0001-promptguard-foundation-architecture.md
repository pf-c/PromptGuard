# 0001. PromptGuard Foundation Architecture and Test Suite Schema

**Date**: 2026-11-26
**Status**: Accepted

## Summary

This specification establishes the architectural foundation and test suite configuration schema for PromptGuard. PromptGuard is a deterministic regression testing framework designed to evaluate language model responses without using language models as judges. The foundation defines the Pydantic version two data models, the YAML test suite schema with strict validation, and the initial command line interface using Typer and Rich.

## Context

Evaluating applications powered by language models presents unique challenges because model completions can be non deterministic while regression testing requires complete reproducibility. PromptGuard addresses this challenge by applying deterministic assertions such as exact string matches, regular expressions, and schema validation against model completions.

Without a rigorous foundational schema, test definitions risk inconsistency across providers and execution environments. In addition, configuration errors must be identified immediately before triggering network calls or consuming provider tokens. The Phase 1 foundation ensures that test suites are strictly validated on disk and that all execution entities have explicit, strongly typed boundaries.

## Requirements

**User stories**:
- As a test engineer, I want to define deterministic LLM test cases in YAML so that my test suite can run predictably in local and continuous integration environments.
- As a CI pipeline operator, I want a validate command that checks test suite syntax and parameters upfront so that invalid runs fail fast without making network calls.
- As a developer, I want clear command line feedback using Rich formatting so that test configurations are easy to debug.

**Acceptance criteria**:
- **AC-1**: The YAML test suite parser loads a single file test suite and validates it strictly against Pydantic version two models, raising structured errors on unknown or invalid fields.
- **AC-2**: Test assertion configurations use a discriminated union on the type field covering all fourteen core assertion types, forbidding extraneous attributes.
- **AC-3**: Suite level defaults for generation parameters, timeouts, and retries merge hierarchically into individual test case definitions using field level precedence: test case overrides provider, which overrides defaults.
- **AC-4**: Unsupported provider options or invalid parameters trigger validation warnings or errors before any execution starts.
- **AC-5**: The command line interface provides a validate subcommand for test suite linting and a run subcommand skeleton that returns structured status codes (zero for clean validation, two for configuration errors, three for execution engine not yet available).

## Options considered

### Option 1: Pydantic v2 Discriminated Unions with Typer CLI

Use Pydantic version two to define all configuration models with discriminated unions for assertions, coupled with a Typer command line interface.

**Pros**:
- High validation speed and strong static type guarantees.
- Discriminated unions provide precise and informative syntax error messages for YAML test authors.
- Clean integration with Typer and Rich for terminal diagnostics.

**Cons**:
- Requires explicit model definitions for all assertion types upfront.

### Option 2: Generic Python Dictionaries with Dynamic Validation

Parse YAML into raw Python dictionaries and execute ad hoc assertion verification at runtime during execution.

**Pros**:
- Minimal initial boilerplate.
- Easy to add experimental assertion keys without changing models.

**Cons**:
- Fails late during test execution rather than failing fast during suite loading.
- Poor developer ergonomics and confusing error messages.
- Violates the core PromptGuard principle that configuration errors must be caught before API execution.

## Decision

**Chosen option**: Option 1: Pydantic v2 Discriminated Unions with Typer CLI

PromptGuard will use Pydantic version two with strict schemas and discriminated unions for assertion definitions, paired with Typer and Rich for the command line interface.

## Proposed stack

| Layer | Choice | Reason |
|---|---|---|
| Language | Python 3.12+ | Modern type hinting syntax and performance improvements |
| Schema & Validation | Pydantic v2 | Fast validation and clean discriminated union support |
| Configuration Format | PyYAML (safe loader with duplicate key detection) | Industry standard for human readable test suites with safe loading |
| Command Line Interface | Typer | Ergonomic CLI framework with type annotations |
| Terminal Output | Rich | Clear diagnostics and formatted validation summaries |
| Packaging & Tools | uv and Hatchling | Fast dependency management and standard build backend |

## Data Model & Configuration Contract

### YAML Test Suite Structure

A PromptGuard test suite file contains top level metadata, global defaults, provider definitions, and a list of test cases:

```yaml
version: "1"
name: "customer-support-regression"
description: "Regression suite for customer support assistant prompts"

defaults:
  timeout: 30.0
  max_retries: 2
  parameters:
    temperature: 0.0

providers:
  - id: "openai-mini"
    provider: "openai"
    model: "gpt-4o-mini"
  - id: "claude-haiku"
    provider: "anthropic"
    model: "claude-3-5-haiku-20241022"

tests:
  - id: "greeting-check"
    description: "Verify assistant greeting contains proper brand mention"
    prompt: "Hello, how can you help me today?"
    providers: ["openai-mini", "claude-haiku"]
    assertions:
      - type: "contains"
        value: "Support"
        critical: true
      - type: "max_length"
        limit: 300
```

### Core Entities & Helper Models

1. **GenerationParams** (`extra="forbid"`):
   - `temperature`: Optional float between 0.0 and 2.0.
   - `max_tokens`: Optional integer strictly greater than 0.
   - `seed`: Optional integer.
   - `top_p`: Optional float between 0.0 and 1.0.

2. **FlakyConfig** (`extra="forbid"`):
   - `enabled`: boolean, default `False`.
   - `max_attempts`: integer greater than or equal to 1, default 3.
   - `pass_threshold`: integer greater than or equal to 1, default 2.
   - Invariant: `pass_threshold` must not exceed `max_attempts`.

3. **TestDefaultsConfig** (`extra="forbid"`):
   - `timeout`: Optional float strictly greater than 0.0 (in seconds).
   - `max_retries`: Optional integer greater than or equal to 0.
   - `flaky`: Optional `FlakyConfig`.
   - `parameters`: Optional `GenerationParams`.
   - `providers`: Optional list of provider identifiers to apply when a test case omits them.

4. **ProviderConfig** (`extra="forbid"`):
   - `id`: unique string identifier across the suite (e.g. `openai-mini`, `gpt4-prod`).
   - `provider`: provider type literal (`openai`, `anthropic`, `gemini`).
   - `model`: model identifier string.
   - `api_key_env`: optional custom environment variable name for the API key.
   - `parameters`: optional `GenerationParams` specific to this provider model.

5. **MessageConfig** (`extra="forbid"`):
   - `role`: literal string (`system`, `user`, `assistant`).
   - `content`: non-empty string.

6. **TestCaseConfig** (`extra="forbid"`):
   - `id`: unique string identifier within the suite.
   - `description`: optional string description.
   - `tags`: list of string tags for test filtering, default empty list.
   - `prompt`: non-empty string prompt or non-empty list of `MessageConfig` objects.
   - `providers`: non-empty list of provider identifiers targeting this test case. Every provider referenced must exist in `suite.providers`.
   - `assertions`: non-empty list of `AssertionConfig`.
   - `flaky`: optional `FlakyConfig` overriding defaults.
   - `parameters`: optional `GenerationParams` overriding defaults.

7. **TestSuiteConfig** (`extra="forbid"`):
   - `version`: literal string `"1"`.
   - `name`: string identifier.
   - `description`: optional string description.
   - `defaults`: optional `TestDefaultsConfig`.
   - `providers`: non-empty list of `ProviderConfig`, with unique `id` values.
   - `tests`: non-empty list of `TestCaseConfig`, with unique `id` values.

### Hierarchical Parameter Merge Precedence

When executing a test case with a given provider, generation parameters and execution configs resolve field by field in this order:
1. `TestCaseConfig` (highest priority)
2. `ProviderConfig`
3. `TestSuiteConfig.defaults` (lowest priority)

Explicit non-null values at a higher level overwrite lower-level values for that specific field.

### Discriminated Union Assertions (`AssertionConfig`)

All assertion models forbid extra fields and inherit common fields:
- `type`: discriminator literal string
- `weight`: float greater than or equal to 0.0, default 1.0
- `critical`: boolean, default `False`
- `severity`: literal enum (`error`, `warning`, `info`), default `error`

Specific variants:
1. `exact_match`: `value: str`, optional `case_sensitive: bool = True`
2. `contains`: `value: str`, optional `case_sensitive: bool = True`
3. `contains_all`: `values: list[str]`, non-empty
4. `contains_any`: `values: list[str]`, non-empty
5. `contains_none`: `values: list[str]`, non-empty
6. `regex`: `pattern: str` (compiled and validated for syntax safety at load time)
7. `regex_not`: `pattern: str` (compiled and validated at load time)
8. `json_schema`: `schema_def: dict` (validated as valid JSON Schema Draft 7/2020-12 at load time)
9. `json_path_exists`: `path: str` (valid JSONPath expression)
10. `valid_json`: no variant-specific fields
11. `min_length`: `limit: int` (character count greater than or equal to 0)
12. `max_length`: `limit: int` (character count greater than or equal to 0)
13. `numeric_range`: optional `min_value: float`, optional `max_value: float` (at least one must be provided; `min_value <= max_value`)
14. `numeric_equals`: `value: float`, optional `tolerance: float = 0.0`

### Command Line Interface Specification

The CLI entrypoint binary is `promptguard`:

- `promptguard validate <path>`:
  - Loads YAML with duplicate key detection.
  - Validates schema structure, regex syntax, JSON Schema validity, and referential integrity between test cases and declared providers.
  - Prints rich formatting with exact field path for any schema error (e.g. `tests[0].assertions[1].limit`).
  - Exit codes: `0` (valid suite), `2` (configuration or schema error).
- `promptguard run <path>`:
  - Executes validation upfront. If validation fails, exits with code `2`.
  - In Phase 1, outputs that the execution engine is scheduled for Phase 3 and exits with code `3` (provider or infrastructure not available).

## Consequences

### Positive
- Strict schema validation eliminates configuration errors before any LLM API call is dispatched.
- Clear error messages pinpoint the exact YAML field path and violation that failed validation.
- Discriminated unions cover all fourteen deterministic assertion types required by PromptGuard.
- Support for multiple models under the same provider without naming collisions.

### Negative
- Requires explicit schema definitions for all options upfront.
- Test authors must adhere strictly to valid field names without typos.

## Follow-up

- Phase 2: Implement the provider adapter interface and normalized request or response models based on `ProviderConfig`.
- Phase 3: Wire the async execution engine, concurrency scheduler, and rate limiters to run the validated test cases.
- Phase 4: Implement the assertion evaluation engine matching the `AssertionConfig` definitions.

## References

- Project rules: AGENTS.md (Phase 1 Foundation and Technology Stack)
- Pydantic v2 Documentation: Discriminated Unions (https://docs.pydantic.dev/latest/concepts/unions/)
- Typer Documentation: Subcommands and CLI Building (https://typer.tiangolo.com/)
