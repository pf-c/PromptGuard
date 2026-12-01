# PromptGuard Scope

## At a glance

| Feature                        | Status      | Spec                                                          |
| ------------------------------ | ----------- | ------------------------------------------------------------- |
| Async execution engine         | in-progress | [0003](../specs/0003-async-execution-engine/index.md)         |
| Deterministic assertion engine | in-progress | [0004](../specs/0004-deterministic-assertion-engine/index.md) |

## Async execution engine (in-progress)

Wire the async runner, concurrency scheduler, rate limiter, and retry policies to dispatch normalized requests through the Phase 2 provider adapters.

**Spec**: [0003](../specs/0003-async-execution-engine/index.md)
**Done when**: Concurrent suite execution runs across providers with independent rate limits, separate transient API retries and flaky assertion retries, clean resource teardown, and CLI `run` exit codes.

- [x] Design it (spec)
- [x] Build it: /develop async execution engine (`code in src/promptguard/core/, src/promptguard/execution/, src/promptguard/cli.py`)
  - Configuration and execution models: add `aiolimiter`, `RateLimitConfig`, concurrency/rate limit config fields, and execution result dataclasses (covers **AC-1**, **AC-2**, **AC-5**)
  - Execution controls: implement `ConcurrencyController`, `ProviderRateLimiter`, `RetryPolicy`, and `FlakyPolicy` (covers **AC-2**, **AC-3**, **AC-4**, **AC-5**)
  - Runner and CLI wiring: implement `ExecutionContext`, `schedule_suite`, `TestExecutor`, `SuiteRunner`, and CLI `run` exit codes (covers **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**, **AC-8**)
  - Automated tests: add unit and integration tests for concurrency, rate limits, retries, flaky separation, cancellation, and CLI `run` (covers **AC-1** through **AC-8**)
- [x] Verify it: /check verify async execution engine
- [x] Test it: /test async execution engine

## Deterministic assertion engine (in-progress)

Implement deterministic evaluators for all 14 YAML assertion types, weighted scoring and severity rules, and wire `evaluate_assertions` as the default evaluator in `SuiteRunner.run`.

**Spec**: [0004](../specs/0004-deterministic-assertion-engine/index.md)
**Done when**: All 14 assertion types evaluate deterministically with per assertion records, weighted scoring, strict JSON and numeric parsing, and `SuiteRunner.run` uses the real evaluator by default.

- [x] Design it (spec)
- [x] Build it: /develop deterministic assertion engine (`code in src/promptguard/assertions/, src/promptguard/config.py, src/promptguard/core/models.py, src/promptguard/core/runner.py`)
  - Assertion models and scoring: define `AssertionResult`, extend `EvaluationOutcome`, and implement `evaluate_assertions` (covers **AC-1**, **AC-2**, **AC-6**)
  - Rule evaluators and registry: tighten JSONPath validation in `config.py`, implement all 14 rule evaluators, and register them in `AssertionRegistry` (covers **AC-3**, **AC-4**, **AC-5**)
  - Runner wiring and tests: default `SuiteRunner.run` to `evaluate_assertions` and add unit and integration tests (covers **AC-1** through **AC-7**)
- [x] Verify it: /check verify deterministic assertion engine
- [x] Test it: /test deterministic assertion engine
