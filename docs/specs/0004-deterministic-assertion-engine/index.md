# 0004. Deterministic Assertion Engine and Evaluator Wiring

**Date**: 2026-12-01
**Status**: In Progress

## Summary

This specification defines the Phase 4 deterministic assertion engine in `src/promptguard/assertions/` and wires it into `SuiteRunner.run`. It evaluates every model response against all 14 configured rule types using deterministic string, regex, JSON, length, and numeric checks with zero language model judging. Each evaluation produces a structured `AssertionResult` list and an aggregated `EvaluationOutcome` so CI runs fail predictably on `error` or `critical` failures while preserving weighted scores.

## Requirements

**User stories**:
- As a test engineer, I want every response evaluated deterministically across all 14 YAML assertion types so that behavioral regressions are caught reliably without nondeterministic judges.
- As a reliability engineer, I want `error` and `critical` assertion failures to fail a test while `warning` and `info` failures only lower the weighted score so that nonblocking checks never cause false CI failures.
- As a developer running `SuiteRunner.run`, I want real assertion evaluation enabled by default so that both library callers and the CLI evaluate responses out of the box.

**Acceptance criteria**:
- **AC-1**: `AssertionResult` in `src/promptguard/assertions/base.py` records `assertion_type`, `passed`, `expected`, `actual`, `failure_reason`, `weight`, `critical`, and `severity` for every evaluated assertion.
- **AC-2**: `EvaluationOutcome` in `src/promptguard/core/models.py` includes `assertion_results: tuple[AssertionResult, ...] = ()` while preserving `passed`, `score`, and `failure_reason` for backward compatibility.
- **AC-3**: `AssertionRegistry` in `src/promptguard/assertions/registry.py` registers and dispatches all 14 assertion types (`exact_match`, `contains`, `contains_all`, `contains_any`, `contains_none`, `regex`, `regex_not`, `json_schema`, `json_path_exists`, `valid_json`, `min_length`, `max_length`, `numeric_range`, `numeric_equals`) and raises `ConfigurationError` for unknown types.
- **AC-4**: JSON assertions (`valid_json`, `json_schema`, `json_path_exists`) parse `response.text` strictly as RFC 8259 JSON (`json.loads` with `parse_constant` rejecting `NaN`, `Infinity`, and `-Infinity`) without stripping markdown code fences; `json_schema` uses `jsonschema.validators.validator_for(schema_def)` and reports the first `ValidationError.message`; `json_path_exists` passes when `len(matches) > 0` (so `null`, `False`, `0`, `""`, and `[]` count as existing), evaluating `$`, dot property access, bracket keys and indices (`['a']`, `[0]`, `[-1]`, `[*]`), wildcards (`.*`), and recursive descent (`..`, visiting descendants), while `_consume_bracket_segment` in `src/promptguard/config.py` rejects unsupported slices, unions, unquoted keys, and `?(...)` filters at config load time.
- **AC-5**: Numeric assertions (`numeric_range`, `numeric_equals`) parse `response.text.strip()` strictly as a finite `float` (rejecting nonnumeric prose, underscores such as `"1_000"`, `NaN`, `+inf`, and `-inf` as failed assertions), using inclusive bounds (`min_value <= val <= max_value` and `abs(val - value) <= tolerance`).
- **AC-6**: `evaluate_assertions` runs every assertion on `test_case.assertions` without short circuiting, computes `score` as `passed_weight / total_weight` (or `1.0` when `total_weight == 0.0` and all assertions pass, `0.0` when `total_weight == 0.0` and any fails), and sets `passed=False` if and only if any assertion with `severity == "error"` or `critical=True` fails (with `failure_reason` summarizing the failing assertions).
- **AC-7**: `SuiteRunner.run` defaults `evaluator` to `evaluate_assertions` when `evaluator=None` is passed, while still accepting any custom `AssertionEvaluator` callback for testing.

## Decision

**Chosen option**: Option 1: Pure Python Rule Evaluators with `AssertionRegistry` and `EvaluationOutcome.assertion_results`

PromptGuard implements all 14 deterministic assertion evaluators in `src/promptguard/assertions/` using Python standard library primitives and `jsonschema`, stores per assertion details on `EvaluationOutcome.assertion_results`, and wires `evaluate_assertions` as the default evaluator in `SuiteRunner.run` (basis: `AGENTS.md` section 2 and section 8, `src/promptguard/config.py`).

**Implementation skills**: `python-best-practices` (`python-best-practices`, `.agents/skills/python-best-practices/`) · `python-pytest` (`python-pytest`, `.agents/skills/python-pytest/`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:

In `src/promptguard/assertions/base.py`:
- `AssertionResult` (frozen dataclass with `slots=True`):
  - `assertion_type: str`
  - `passed: bool`
  - `expected: Any`
  - `actual: Any`
  - `failure_reason: str | None = None`
  - `weight: float = 1.0`
  - `critical: bool = False`
  - `severity: AssertionSeverity = "error"`

In `src/promptguard/core/models.py`:
- `EvaluationOutcome` (frozen dataclass with `slots=True`):
  - `passed: bool`
  - `score: float = 1.0`
  - `failure_reason: str | None = None`
  - `assertion_results: tuple[AssertionResult, ...] = ()`

**API surface**:

| Component or Function | Key Inputs | Key Outputs | Role and Key Errors |
|---|---|---|---|
| `AssertionEvaluatorFn` | `config: AssertionConfig, response_text: str` | `AssertionResult` | Type alias for a single rule evaluator function |
| `AssertionRegistry` | `register(assertion_type, fn)`, `get(assertion_type)` | `AssertionEvaluatorFn` | Maps `AssertionConfig.type` to its evaluator; raises `ConfigurationError` on missing type |
| `default_registry` | none | `AssertionRegistry` | Prepopulated registry with all 14 built in deterministic evaluators |
| `evaluate_jsonpath` | `data: Any, path: str` | `list[Any]` | Evaluates validated JSONPath expression against parsed JSON; raises `ConfigurationError` on malformed path |
| `evaluate_assertions` | `test_case: TestCaseConfig, response: NormalizedResponse, *, registry: AssertionRegistry \| None = None` | `EvaluationOutcome` | Evaluates all assertions on `test_case`, aggregates weighted score and `passed`, builds `EvaluationOutcome` |
| `SuiteRunner.run` | `suite: TestSuiteConfig, *, evaluator: AssertionEvaluator \| None = None, ...` | `SuiteExecutionResult` | Uses `evaluate_assertions` when `evaluator is None` |

**Value sourcing**:

| Action | Value produced or displayed | Source |
|---|---|---|
| Individual assertion check | `AssertionResult.passed`, `expected`, `actual`, `failure_reason` | Computed from `AssertionConfig` fields and `response.text` |
| Rule metadata | `weight`, `critical`, `severity` | Copied directly from `BaseAssertionConfig` on each `AssertionConfig` |
| Aggregate score | `EvaluationOutcome.score` | `sum(r.weight for r in results if r.passed) / sum(r.weight for r in results)` when total weight > 0, else `1.0` if all passed else `0.0` |
| Aggregate pass status | `EvaluationOutcome.passed` | `not any((not r.passed) and (r.severity == "error" or r.critical) for r in results)` |
| Failure summary | `EvaluationOutcome.failure_reason` | `"; ".join(r.failure_reason for r in blocking_failures if r.failure_reason)` (falling back to all failed `warning`/`info` reasons only if `passed` is `False` with empty message, else `None` when `passed` is `True`) |
| Default runner evaluator | `ExecutionContext.evaluator` | `evaluate_assertions` in `SuiteRunner.run` when caller passes `evaluator=None` |

**Key invariants**:
- All evaluation is strictly deterministic: identical `(test_case, response)` inputs always produce identical `EvaluationOutcome` and `AssertionResult` values.
- Rule semantics are fixed: `contains_all`, `contains_any`, and `contains_none` are strictly case sensitive; `regex` and `regex_not` use `re.search` with default flags (`0`); `min_length` and `max_length` measure raw `len(response.text)` without stripping.
- `AssertionResult` fields are populated consistently: `expected` holds the configured target (`value`, `values`, `pattern`, `schema_def`, `path`, `limit`, `(min_value, max_value)`, `(value, tolerance)`, or `"valid JSON"`), and `actual` holds `response.text` for string/regex/JSON checks, `len(response.text)` for length checks, and the parsed `float` (or raw `response.text` on parse failure) for numeric checks.
- Every assertion in `test_case.assertions` is evaluated on every response; evaluation never short circuits on an early failure. If `evaluate_assertions` is called directly with an empty assertion list, it returns `passed=True, score=1.0, assertion_results=()`.
- `warning` and `info` assertions never cause `EvaluationOutcome.passed` to become `False` unless `critical=True` is set on that assertion.
- Model output is treated as untrusted text: `json.loads` and `float` parsing never execute code, and invalid JSON or nonfinite floats produce a failed `AssertionResult` rather than an unhandled exception.
- Dependency direction stays acyclic: `assertions/base.py` defines `AssertionResult` with no imports from `core/`; `core/models.py` imports `AssertionResult` from `assertions/base.py`; `evaluate_assertions` imports `EvaluationOutcome` from `core/models.py` inside its module/function (or via `assertions/evaluator.py`) so `assertions/` never creates a circular import with `core/`.

**Security model**:
- No `eval`, `exec`, or dynamic code execution from YAML configuration or model output.
- JSONPath evaluation supports structural path traversal only (`$`, `.`, `..`, `[...]`), with no script filter expressions (`?(...)`).

**Critical test scenarios**:
- Happy path across all 14 assertion types: each assertion type passes on matching responses and fails with a clear `failure_reason` on mismatching responses, verifies **AC-1**, **AC-3**, **AC-4**, **AC-5**.
- JSONPath coverage: `json_path_exists` handles dot paths, quoted bracket keys, array indices, `[*]`, `.*`, recursive descent `..`, and returns a clean failure on invalid JSON, verifies **AC-4**.
- Numeric edge cases: `numeric_range` and `numeric_equals` reject `"NaN"`, `"inf"`, `"-inf"`, and prose like `"The answer is 42"` as failed assertions, verifies **AC-5**.
- Weighted scoring and severity rules: a failing `warning` or `info` assertion lowers `score` while keeping `passed=True` when all `error` and `critical` assertions pass; a failing `critical=True` assertion (even with `severity="info"` or `weight=0.0`) sets `passed=False`, verifies **AC-2**, **AC-6**.
- End to end runner integration: `SuiteRunner.run(suite)` with `evaluator=None` evaluates real assertions on mocked provider responses and triggers `FlakyPolicy` retries when assertions fail on attempt 1 and pass on later attempts, verifies **AC-7**.

## Build plan

1. Define `AssertionResult` and `evaluate_assertions` in `src/promptguard/assertions/base.py`, and extend `EvaluationOutcome` in `src/promptguard/core/models.py` with `assertion_results: tuple[AssertionResult, ...] = ()`, satisfies **AC-1**, **AC-2**, **AC-6**.
2. Tighten `_consume_bracket_segment` in `src/promptguard/config.py` to reject unsupported JSONPath bracket syntax upfront, and implement string, length, regex, numeric, JSON, JSON Schema, and recursive JSONPath rule evaluators in `src/promptguard/assertions/exact.py`, `regex.py`, `json_schema.py`, and `rules.py`, satisfies **AC-3**, **AC-4**, **AC-5**.
3. Implement `AssertionRegistry` and `default_registry` in `src/promptguard/assertions/registry.py` and export public symbols in `src/promptguard/assertions/__init__.py`, satisfies **AC-3**.
4. Wire `evaluate_assertions` as the default evaluator in `SuiteRunner.run` (`src/promptguard/core/runner.py`) and verify CLI `run` behavior, satisfies **AC-7**.
5. Add comprehensive unit tests in `tests/unit/test_assertions.py` and integration tests in `tests/integration/test_runner.py`, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**.

## Consequences

**Positive**:
- Zero new third party dependencies are added to `pyproject.toml`.
- `json_path_exists` evaluation matches `config.py`'s existing `_validate_jsonpath` grammar one for one.
- Phase 5 SQLite persistence will receive complete per assertion records directly from `AttemptRecord.evaluation.assertion_results`.

**Negative / tradeoffs**:
- The pure Python JSONPath evaluator covers structural traversal (`$`, `.`, `..`, `[...]`, `*`) rather than full RFC 9535 filter predicates (`?(...)`), which would require adding a library later if requested.
- Existing tests calling `SuiteRunner.run` without an explicit `evaluator` will now run real assertions against mocked responses, so any test using dummy response text that does not satisfy its `TestCaseConfig.assertions` must either pass `evaluator=default_evaluator` or use matching response text.

**Neutral**:
- `default_evaluator` in `src/promptguard/core/context.py` remains available for callers or tests that explicitly want a no-op pass evaluator.

## Follow-up

- Phase 5: Persist `EvaluationOutcome.assertion_results` rows into SQLite via `src/promptguard/storage/`.
