# 0003. Async Execution Engine, Concurrency Scheduler, and Rate Limiting

**Date**: 2026-11-29
**Status**: In Progress

## Summary

This specification defines the Phase 3 execution engine that wires PromptGuard's async runner, concurrency scheduler, rate limiter, and retry policies to the Phase 2 provider adapters. It executes test cases concurrently across multiple language model providers while keeping vendor rate limits independent, separating network retries from flaky assertion retries, and cleaning up all network clients on exit or cancellation.

## Requirements

**User stories**:
- As a test engineer, I want PromptGuard to run my test suite concurrently across providers while respecting each provider's rate limits so that suites finish quickly without triggering avoidable throttling.
- As a reliability engineer, I want transient API retries kept strictly separate from flaky test retries so that network blips never disguise real model regressions.
- As a CI operator, I want the CLI run command to execute the suite, report clear statuses, and return deterministic exit codes so that pipelines fail only for configured reasons.

**Acceptance criteria**:
- **AC-1**: Suite configuration supports optional `concurrency` (integer >= 1) and `rate_limit` (`max_rate >= 1.0` and optional `time_period > 0.0` in seconds) fields on `TestDefaultsConfig` and `ProviderConfig`, validated upfront by Pydantic before any execution starts.
- **AC-2**: `SuiteRunner` expands `(test_case, provider)` pairs into scheduled work items, validates provider capabilities upfront via `adapter.validate_request`, builds `NormalizedRequest` instances via `build_normalized_request`, and executes them concurrently using `asyncio.TaskGroup` bounded by both a global `asyncio.Semaphore` and independent per `provider_id` semaphores in deterministic scheduled order.
- **AC-3**: Each configured `provider_id` with a `rate_limit` owns an independent `aiolimiter.AsyncLimiter` instance that acquires capacity before each adapter `execute` call (including API retries) without blocking other providers; providers without a `rate_limit` proceed without throttling.
- **AC-4**: Transient provider errors (`ProviderTransientError`, where `is_retryable` is `True`) are retried up to `max_retries` (0 based retry count, so `max_retries=3` means 1 initial call plus up to 3 retries) using exponential backoff with full jitter, honoring `retry_after` when present and failing immediately if `retry_after` exceeds `max_retry_delay` (default 60.0 seconds); permanent errors (`ProviderPermanentError`) are never retried.
- **AC-5**: Flaky test retries execute after a successful adapter response fails an injected evaluator callback (`AssertionEvaluator`), running up to `flaky.max_attempts` (stopping immediately on attempt 1 `PASS`, or once `pass_count >= pass_threshold` for `FLAKY`, or once remaining attempts cannot reach `pass_threshold` for `FAIL`) while preserving every individual `AttemptRecord`; any unrecovered provider error aborts flaky retries and records `ERROR`.
- **AC-6**: By default, a permanent error or exhausted retries on one `(test_case, provider)` pair records `ERROR` status and allows remaining pairs to complete; when `fail_fast` is enabled, the first `ERROR` or `FAIL` cancels remaining sibling tasks inside `TaskGroup`, marks uncompleted items as `SKIPPED`, sets `aborted=True`, and still preserves external `asyncio.CancelledError` propagation.
- **AC-7**: `SuiteRunner` accepts an optional `ProviderRegistry` for testing and otherwise creates and manages its own `ProviderRegistry` inside a `try ... finally` lifecycle that awaits `registry.aclose()`, guaranteeing connection pools close cleanly on normal completion, partial failure, or cancellation.
- **AC-8**: The CLI `run` command (`promptguard run <suite_path>` with `--fail-fast`, `--strict-flaky`, `--strict-capabilities`) loads and validates the YAML suite, runs `SuiteRunner` via `asyncio.run`, prints a Rich summary table, and exits with `ExitCode.SUCCESS` (0), `ExitCode.ASSERTION_FAILURE` (1), `ExitCode.CONFIG_ERROR` (2), `ExitCode.PROVIDER_ERROR` (3), or `ExitCode.INTERNAL_ERROR` (4).

## Decision

**Chosen option**: Option 1: Structured `asyncio.TaskGroup` with Layered Semaphores, `aiolimiter` Per Provider, and Injected Evaluator Callback

PromptGuard will orchestrate suite execution through `SuiteRunner` and `TestScheduler` using `asyncio.TaskGroup`, layered global and per provider semaphores, independent `aiolimiter.AsyncLimiter` instances per `provider_id`, separate `RetryPolicy` and `FlakyPolicy` helpers, and an optional `AssertionEvaluator` protocol for Phase 4 integration.

**Implementation skills**: `python-best-practices` (`python-best-practices`, `.agents/skills/python-best-practices/`) · `python-async-best-practices` (`python-async-best-practices`, `.agents/skills/python-async-best-practices/`) · `python-pytest` (`python-pytest`, `.agents/skills/python-pytest/`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:

Configuration additions in `src/promptguard/config.py`:
- `RateLimitConfig(BaseModel)`: `max_rate: StrictFloat = Field(ge=1.0)` and `time_period: StrictFloat = Field(default=60.0, gt=0.0)`, forbidding extra fields.
- `TestDefaultsConfig`: add `concurrency: StrictInt | None = Field(default=None, ge=1)` and `rate_limit: RateLimitConfig | None = None`.
- `ProviderConfig`: add `concurrency: StrictInt | None = Field(default=None, ge=1)` and `rate_limit: RateLimitConfig | None = None`.

Execution result and scheduling models in `src/promptguard/core/models.py` and `src/promptguard/core/context.py`:
- `ExecutionStatus = Literal["PASS", "FAIL", "FLAKY", "ERROR", "SKIPPED"]`
- `EvaluationOutcome` (frozen dataclass): `passed: bool`, `score: float = 1.0`, `failure_reason: str | None = None`.
- `ScheduledWorkItem` (frozen dataclass): `index: int`, `test_case: TestCaseConfig`, `provider_config: ProviderConfig`, `resolved: ResolvedExecutionConfig`, `request: NormalizedRequest`.
- `ExecutionContext` (dataclass): `registry: ProviderRegistry`, `concurrency: ConcurrencyController`, `rate_limiter: ProviderRateLimiter`, `evaluator: AssertionEvaluator`, `retry_base_delay: float = 1.0`, `max_retry_delay: float = 60.0`.
- `AttemptRecord` (frozen dataclass): `attempt_number: int` (1 based flaky attempt), `api_attempts: int` (total adapter calls including API retries), `status: Literal["PASS", "FAIL", "ERROR"]`, `response: NormalizedResponse | None`, `evaluation: EvaluationOutcome | None`, `error_type: str | None` (`type(exc).__name__` on unrecovered error, else `None`), `error_message: str | None`, `duration_ms: float` (wall clock `time.perf_counter()` milliseconds for the attempt).
- `TestExecutionResult` (frozen dataclass): `test_id: str`, `provider_id: str`, `provider: ProviderName`, `model: str`, `status: ExecutionStatus`, `attempts: tuple[AttemptRecord, ...]`, `final_response: NormalizedResponse | None` (last non `None` response across attempts), `duration_ms: float` (total `time.perf_counter()` milliseconds for the test item).
- `SuiteExecutionResult` (frozen dataclass): `suite_name: str`, `results: tuple[TestExecutionResult, ...]` (ordered by `ScheduledWorkItem.index`), `total_duration_ms: float`, `aborted: bool = False`.

**State transitions**:
- Single flaky attempt lifecycle: `PENDING -> RATE_LIMITED -> SEMAPHORE_ACQUIRED -> DISPATCHED -> SEMAPHORE_RELEASED -> (TRANSIENT_ERROR -> BACKOFF_WAIT -> RATE_LIMITED)* -> RESPONSE_RECEIVED -> EVALUATED (PASS | FAIL)` or `-> ERROR`.
- Test execution lifecycle across flaky attempts: `attempt_1 PASS -> PASS` immediately; `attempt_1 FAIL` with flaky disabled `-> FAIL`; `attempt_1 FAIL` with flaky enabled `->` repeat up to `max_attempts`, stopping early with `FLAKY` once `pass_count >= pass_threshold` or `FAIL` once `pass_count + remaining < pass_threshold`; any unrecovered `ProviderError` aborts flaky retries and records `ERROR`.

**API surface**:

| Component or Method | Key Inputs | Key Outputs | Role and Key Errors |
|---|---|---|---|
| `AssertionEvaluator` | `test_case: TestCaseConfig, response: NormalizedResponse` | `EvaluationOutcome` | `Callable[[TestCaseConfig, NormalizedResponse], EvaluationOutcome]`; defaults to always passing |
| `ConcurrencyController` | `global_limit: int \| None, provider_limits: dict[str, int]` | async context manager `acquire(provider_id)` | Acquires per provider semaphore (if configured for `provider_id`) then global semaphore (if set) in fixed order |
| `ProviderRateLimiter` | `provider_limits: dict[str, RateLimitConfig]` | async `acquire(provider_id)` | Holds one `aiolimiter.AsyncLimiter` per configured `provider_id`; no op for unconfigured providers |
| `RetryPolicy` | `max_retries: int, base_delay: float = 1.0, max_retry_delay: float = 60.0, rng: random.Random \| None = None` | `RetryDecision(should_retry, delay_seconds, reason)` | Evaluates `ProviderTransientError` (`is_retryable=True`) vs permanent errors using 0 based attempt index; `delay_seconds=0.0` when `should_retry=False`; rejects if `retry_after > max_retry_delay` |
| `FlakyPolicy` | `config: FlakyConfig` | `ExecutionStatus` | Classifies completed attempt outcomes (`PASS`, `FLAKY`, `FAIL`, `ERROR`) |
| `TestExecutor.execute_one` | `work_item: ScheduledWorkItem, adapter: BaseProviderAdapter, context: ExecutionContext` | `TestExecutionResult` | Runs flaky loop, API retry loop, per call rate limiter + semaphore acquisition, and evaluator callback |
| `schedule_suite` | `suite: TestSuiteConfig, *, strict_capabilities: bool = False` | `list[ScheduledWorkItem]` | Expands `(test_case, provider)` pairs in deterministic order and builds `NormalizedRequest` objects |
| `SuiteRunner.run` | `suite: TestSuiteConfig, *, evaluator: AssertionEvaluator \| None = None, registry: ProviderRegistry \| None = None, fail_fast: bool = False, strict_capabilities: bool = False` | `SuiteExecutionResult` | Validates capabilities upfront, runs `TaskGroup` with tracked tasks, cancels siblings on `fail_fast`, closes owned registry |

**Value sourcing**:

| Action | Value produced or displayed | Source |
|---|---|---|
| Work item expansion | `provider_ids` per test case | `test_case.providers` if set, else `suite.defaults.providers` |
| Concurrency bounds | `global_limit`, `provider_limits` | `suite.defaults.concurrency` (default 10 when unset) and `provider.concurrency` (only configured when set on `ProviderConfig`, otherwise shares global limit) |
| Rate limiters | `AsyncLimiter(max_rate, time_period)` per `provider_id` | `provider.rate_limit` if set, else `suite.defaults.rate_limit` if set, else unlimited |
| API retry delay | `delay_seconds` | `0.0` when `should_retry=False`; `max(0.0, error.retry_after)` when present and `<= max_retry_delay`; otherwise `rng.uniform(0.0, min(max_retry_delay, base_delay * (2 ** retry_index)))` |
| Flaky classification | `status: ExecutionStatus` | Computed from `attempts` statuses and `resolved_config.flaky.pass_threshold` |
| CLI exit code | `ExitCode` integer | `CONFIG_ERROR` (2) on invalid YAML/Pydantic/strict capability errors; `PROVIDER_ERROR` (3) if any result has `ERROR` or suite aborted on error; `ASSERTION_FAILURE` (1) if any `FAIL` (or `FLAKY` with `--strict-flaky`); `INTERNAL_ERROR` (4) on unexpected non `PromptGuardError` exceptions; else `SUCCESS` (0) |

**Key invariants**:
- Acquire `ProviderRateLimiter` before `ConcurrencyController`, and acquire `ConcurrencyController` tightly around each single `adapter.execute` call (releasing it before `BACKOFF_WAIT`), so waiting on rate limits or retry backoff never holds concurrency slots.
- Inside `ConcurrencyController`, always acquire the per provider semaphore first and then the global semaphore in fixed order to prevent deadlocks and avoid holding global slots while waiting on a provider limit.
- API retries occur inside a single flaky attempt, never incrementing the flaky attempt counter.
- `asyncio.CancelledError` is never caught and turned into an `AttemptRecord` error; cleanup runs in `finally` and cancellation propagates.
- Each `SuiteRunner.run` invocation constructs fresh `asyncio.Semaphore` and `aiolimiter.AsyncLimiter` instances on the active event loop so loop mismatches never occur.
- Vendor SDK types never cross `BaseProviderAdapter` into `core/` or `execution/`.

**Security model**:
- Credentials remain encapsulated inside `BaseProviderAdapter` and `ProviderRegistry`; `AttemptRecord.error_message` stores only sanitized messages produced by adapter error translation.
- No secrets or raw prompt payloads are logged at INFO level.

**Critical test scenarios**:
- Happy path concurrent dispatch: multiple tests across multiple providers complete concurrently and return `PASS` results with accurate attempt records, verifies **AC-2**, **AC-7**.
- Global and per provider concurrency cap: running 10 work items with global limit 3 and provider limit 2 never exceeds 3 total in flight or 2 per provider in flight, verifies **AC-1**, **AC-2**.
- Independent per provider rate limiting: throttling provider A with a strict `RateLimitConfig` does not delay requests to provider B, verifies **AC-3**.
- Transient retry and permanent fast fail: `ProviderRateLimitError` with `retry_after` retries with backoff and succeeds; `ProviderAuthenticationError` fails immediately on attempt 1 with `ERROR`, verifies **AC-4**.
- `Retry-After` exceeding `max_retry_delay`: a `ProviderRateLimitError` with `retry_after=120.0` when `max_retry_delay=60.0` aborts retries immediately without sleeping 120s, verifies **AC-4**.
- Flaky retry separation: injected evaluator fails attempt 1, passes attempts 2 and 3, producing `FLAKY` status with 3 `AttemptRecord` entries, verifies **AC-5**.
- Cancellation and `fail_fast` cleanup: cancelling the runner or hitting `fail_fast` cancels pending tasks, propagates `CancelledError` when externally cancelled, and calls `registry.aclose()`, verifies **AC-6**, **AC-7**.
- CLI `run` exit codes: mock registry/runner returns `0` on all pass, `1` on assertion fail, `3` on provider error, verifies **AC-8**.

## Build plan

1. Add `aiolimiter>=1.2` to `pyproject.toml` dependencies and add `RateLimitConfig`, `concurrency`, and `rate_limit` fields to `TestDefaultsConfig` and `ProviderConfig` in `src/promptguard/config.py`, satisfies **AC-1**.
2. Define `ExecutionStatus`, `EvaluationOutcome`, `AttemptRecord`, `TestExecutionResult`, and `SuiteExecutionResult` in `src/promptguard/core/models.py`, satisfies **AC-2**, **AC-5**.
3. Implement `ConcurrencyController` in `src/promptguard/execution/concurrency.py` and `ProviderRateLimiter` in `src/promptguard/execution/rate_limiter.py`, satisfies **AC-2**, **AC-3**.
4. Implement `RetryPolicy` in `src/promptguard/execution/retry.py` and `FlakyPolicy` in `src/promptguard/execution/flaky.py`, satisfies **AC-4**, **AC-5**.
5. Implement `ExecutionContext` in `src/promptguard/core/context.py`, `TestScheduler` in `src/promptguard/core/scheduler.py`, `TestExecutor` in `src/promptguard/core/executor.py`, and `SuiteRunner` in `src/promptguard/core/runner.py`, satisfies **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**.
6. Wire the `run` command in `src/promptguard/cli.py` to execute `SuiteRunner` and map `SuiteExecutionResult` to `ExitCode` and Rich output, satisfies **AC-8**.
7. Add unit and integration tests for concurrency, rate limiting, retry backoff, flaky separation, cancellation, registry cleanup, and CLI exit codes in `tests/unit/test_execution.py` and `tests/integration/test_runner.py`, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**, **AC-8**.

## Consequences

**Positive**:
- Provider throttling on one vendor never blocks or starves concurrent work on other vendors.
- Network retries and flaky assertion retries are cleanly isolated, preserving accurate diagnostic history for Phase 5 SQLite persistence.
- Injected `AssertionEvaluator` keeps `core/` decoupled from `assertions/` while enabling full Phase 3 testing today.

**Negative / tradeoffs**:
- Adding `aiolimiter` introduces one new runtime dependency (already planned in `AGENTS.md`).
- Acquiring the rate limiter before the concurrency semaphore prevents slot starvation, though a large burst of queued coroutines remains suspended in memory until rate capacity opens.

**Neutral**:
- Existing `TestDefaultsConfig` and `ProviderConfig` YAML files remain backward compatible because `concurrency` and `rate_limit` are optional.

## Follow-up

- Phase 4: Implement deterministic assertion evaluators in `src/promptguard/assertions/` and pass the real `AssertionEvaluator` into `SuiteRunner.run`.
- Phase 5: Persist `SuiteExecutionResult`, `TestExecutionResult`, and `AttemptRecord` objects to SQLite via `src/promptguard/storage/`.
