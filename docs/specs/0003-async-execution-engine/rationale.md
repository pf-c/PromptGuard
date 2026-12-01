# 0003. Async Execution Engine Rationale

## Context

PromptGuard now has validated YAML test suite schemas (Phase 1) and isolated async provider adapters with normalized requests, normalized responses, and classified exceptions (Phase 2). The execution modules (`runner.py`, `scheduler.py`, `executor.py`, `context.py`, `concurrency.py`, `rate_limiter.py`, `retry.py`, `flaky.py`) currently exist only as empty placeholder stubs.

To run real evaluation suites reliably in local terminals and CI pipelines, PromptGuard must dispatch many `(test_case, provider)` calls concurrently without exhausting local file descriptors, violating vendor rate limits, or conflating transient network failures with non deterministic model behavior.

## Options considered

### Option 1: Structured `asyncio.TaskGroup` with Layered Semaphores, `aiolimiter` Per Provider, and Injected Evaluator Callback

Use Python's standard `asyncio.TaskGroup` inside `SuiteRunner` to supervise all scheduled `(test_case, provider)` tasks, bound in flight work with a global `asyncio.Semaphore` and per `provider_id` semaphores, throttle per `provider_id` call rates with `aiolimiter.AsyncLimiter`, separate `RetryPolicy` and `FlakyPolicy`, and accept an optional `AssertionEvaluator` callback (basis: `AGENTS.md` Technology Stack and `python-async-best-practices` `async-own-your-tasks` / `async-bound-concurrency`).

**Pros**:
- Structured concurrency guarantees no orphaned background tasks survive cancellation or `fail_fast`.
- `aiolimiter` provides battle tested leaky bucket rate limiting without custom timing math.
- Independent semaphores and limiters per `provider_id` isolate slow or throttled vendors from healthy ones.
- Optional evaluator callback lets Phase 3 implement and test flaky retries before Phase 4 assertions exist.

**Cons**:
- Requires adding `aiolimiter` as a runtime dependency in `pyproject.toml`.
- All limiter and semaphore objects must be instantiated per event loop inside `SuiteRunner.run`.

### Option 2: `asyncio.gather` with a Custom Token Bucket and Deferred Flaky Retries

Use `asyncio.gather(..., return_exceptions=True)` with a hand written token bucket class for rate limiting, and defer flaky retry execution until Phase 4 assertions are implemented.

**Pros**:
- Zero new third party dependencies.
- Simpler initial runner loop without an evaluator protocol.

**Cons**:
- `asyncio.gather` does not automatically cancel sibling tasks on `fail_fast` or external cancellation without manual task tracking (basis: `python-async-best-practices` `async-own-your-tasks`).
- Hand rolled token bucket timing is prone to subtle drift and clock edge cases under `asyncio`.
- Deferring flaky retries leaves `execution/flaky.py` untested until Phase 4, risking rework of `AttemptRecord` models.

### Option 3: Worker Queue Pool (`asyncio.Queue`) with Fixed Worker Coroutines

Spawn a fixed pool of N worker coroutines pulling `(test_case, provider)` work items from an `asyncio.Queue`.

**Pros**:
- Caps memory for huge suites by bounding active task objects to N workers.

**Cons**:
- A single global worker pool cannot easily enforce independent per provider concurrency limits without per provider queues and complex shutdown sentinels.
- Harder to reason about `fail_fast` draining and exception propagation compared to `TaskGroup`.

## Rationale

Option 1 directly satisfies the non negotiable constraints in `AGENTS.md` (bounded concurrency, independent provider rate limits, `aiolimiter` in the technology stack, and strict separation of API retries from flaky retries) while avoiding the cancellation and shutdown pitfalls of `asyncio.gather` and worker queues (basis: `AGENTS.md` sections 3, 5, and 7).

Acquiring `ProviderRateLimiter` before `ConcurrencyController` ensures that a heavily throttled provider sleeps outside the global semaphore, allowing unthrottled providers to use available concurrency slots. Putting `RetryPolicy` inside `FlakyPolicy`'s per attempt loop preserves a clean 1 to many relationship where transient network recoveries do not inflate flaky failure counts. Finally, an optional `AssertionEvaluator` protocol keeps `core/` decoupled from `assertions/` today and makes Phase 4 integration a single parameter wire up.

## References

**Project sources**:
- `AGENTS.md` (Sections 3, 5, 7, 10, and 13: technology stack, async conventions, retry rules, CLI exit codes)
- `docs/specs/0002-provider-adapter-interface/index.md` (normalized request/response models and transient vs permanent exception hierarchy)
- `.agents/skills/python-async-best-practices/SKILL.md` (`async-own-your-tasks`, `async-bound-concurrency`, `async-preserve-cancellation`)
- `.agents/skills/python-best-practices/SKILL.md` (`error-specific-exceptions`, `types-avoid-any`)

**Practices & standards**:
- Structured concurrency with `asyncio.TaskGroup`
- Leaky bucket rate limiting
- Exponential backoff with full jitter and `Retry-After` capping

**Links**:
- Python asyncio Coroutines and Tasks (`TaskGroup`): https://docs.python.org/3/library/asyncio-task.html
- Python asyncio Synchronization Primitives (`Semaphore`): https://docs.python.org/3/library/asyncio-sync.html
- aiolimiter PyPI Package: https://pypi.org/project/aiolimiter/
- aiolimiter Official Documentation: https://aiolimiter.readthedocs.io/
