# 0004. Deterministic Assertion Engine — Rationale

## Context

PromptGuard Phase 1 (`src/promptguard/config.py`) already defines and validates 14 deterministic assertion configuration models (`ExactMatchAssertion`, `ContainsAssertion`, `ContainsAllAssertion`, `ContainsAnyAssertion`, `ContainsNoneAssertion`, `RegexAssertion`, `RegexNotAssertion`, `JsonSchemaAssertion`, `JsonPathExistsAssertion`, `ValidJsonAssertion`, `MinLengthAssertion`, `MaxLengthAssertion`, `NumericRangeAssertion`, `NumericEqualsAssertion`), each carrying `weight`, `critical`, and `severity` (`error`, `warning`, `info`). Phase 3 (`src/promptguard/core/runner.py`) introduced the `AssertionEvaluator` callback and `EvaluationOutcome`, defaulting to a placeholder `default_evaluator` that always passes.

Without Phase 4, PromptGuard cannot detect actual behavioral regressions in model responses, nor can `FlakyPolicy` distinguish passing responses from failing ones during suite execution. We need a deterministic, zero LLM judge evaluation engine that implements all 14 assertion types, enforces consistent severity and weighted scoring rules, and plugs cleanly into `SuiteRunner.run`.

## Options considered

### Option 1: Pure Python Rule Evaluators with `AssertionRegistry` and `EvaluationOutcome.assertion_results`

Implement each of the 14 assertion types as pure Python functions (using `re`, `json`, `math`, and the already installed `jsonschema` package) registered in `AssertionRegistry`, including a pure Python recursive JSONPath evaluator aligned with `config.py`'s `_validate_jsonpath` syntax. Extend `EvaluationOutcome` with `assertion_results: tuple[AssertionResult, ...] = ()` and wire `evaluate_assertions` as the default evaluator in `SuiteRunner.run`.

**Pros**:
- Adds zero new runtime dependencies and keeps the package footprint minimal.
- `json_path_exists` evaluation matches `config.py` validation grammar exactly, eliminating any mismatch between config validation and runtime evaluation.
- Backward compatible extension to `EvaluationOutcome` gives Phase 5 persistence full per assertion visibility without breaking Phase 3 callers.

**Cons**:
- Does not support RFC 9535 filter predicates (`?(...)`) or script expressions without future extension.
- Requires maintaining our own small recursive JSONPath traversal function (~60 lines).

### Option 2: External `jsonpath-ng` Library with Separate Evaluation Wrapper

Add `jsonpath-ng` as a runtime dependency in `pyproject.toml` for `json_path_exists`, and keep `EvaluationOutcome` unchanged while returning per assertion details through a separate side channel.

**Pros**:
- Offloads JSONPath parsing and evaluation to an external library with filter expression support.
- Leaves `EvaluationOutcome` completely untouched.

**Cons**:
- Introduces a new dependency whose grammar differs from `_validate_jsonpath` in `config.py`, creating validation vs runtime drift.
- Keeping `AssertionResult` outside `EvaluationOutcome` forces Phase 5 storage and reporting to wire a second return channel alongside `SuiteExecutionResult`.

### Option 3: Lenient Extraction by Default with Short Circuiting

Strip markdown code fences for JSON assertions, extract the first number from prose for numeric assertions, and stop evaluating a test case on the first `error` or `critical` failure.

**Pros**:
- Tolerates chatty model formatting when prompts do not enforce raw JSON or bare numbers.
- Saves negligible microseconds by skipping remaining assertions after an early failure.

**Cons**:
- Violates deterministic strictness when testing whether a model actually obeyed formatting constraints (for example, returning raw JSON without markdown wrappers).
- Short circuiting hides downstream assertion failures and weighted score diagnostics that engineers need in CI reports.

## Rationale

Option 1 is the right fit for PromptGuard because determinism, explicitness, and clean CI diagnostics take priority over permissive heuristics (basis: `AGENTS.md` section 2 and section 8). Strict parsing for JSON and finite floats ensures that a model wrapping output in markdown fences or returning `NaN` fails immediately when a strict format is expected, rather than silently passing (basis: strict boundary validation practice). Evaluating every assertion without short circuiting and carrying `assertion_results` on `EvaluationOutcome` gives engineers and Phase 5 storage complete visibility into every rule on every attempt (basis: spec `0003-async-execution-engine` data flow). Finally, implementing JSONPath traversal directly against `_validate_jsonpath`'s grammar avoids dependency sprawl and guarantees that any path accepted at config load time executes predictably at runtime (basis: `src/promptguard/config.py`).

## References

**Project sources**:
- `AGENTS.md` (Section 2: Non-Negotiable Requirements; Section 8: Assertion Engine Rules)
- `src/promptguard/config.py` (`AssertionConfig` union and `_validate_jsonpath`)
- `docs/specs/0003-async-execution-engine/index.md` (`EvaluationOutcome`, `AssertionEvaluator`, and `SuiteRunner.run`)

**Practices & standards**:
- Strict boundary validation and explicit failure reporting for untrusted model output
- Deterministic weighted scoring with nonblocking `warning` / `info` diagnostics and blocking `error` / `critical` gates
