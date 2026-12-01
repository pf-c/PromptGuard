"""Unit tests for Phase 3 execution controls, config fields, and scheduler."""

from __future__ import annotations

import asyncio
import random

import pytest
from pydantic import ValidationError

from promptguard.config import FlakyConfig, RateLimitConfig, TestSuiteConfig
from promptguard.core.models import AttemptRecord, EvaluationOutcome
from promptguard.core.scheduler import schedule_suite
from promptguard.exceptions import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderServerError,
)
from promptguard.execution.concurrency import ConcurrencyController
from promptguard.execution.flaky import FlakyPolicy
from promptguard.execution.rate_limiter import ProviderRateLimiter
from promptguard.execution.retry import RetryPolicy


def _make_attempt(
    attempt_number: int,
    status: str,
    *,
    api_attempts: int = 1,
) -> AttemptRecord:
    return AttemptRecord(
        attempt_number=attempt_number,
        api_attempts=api_attempts,
        status=status,  # type: ignore[arg-type]
        response=None,
        evaluation=EvaluationOutcome(passed=(status == "PASS")) if status != "ERROR" else None,
        error_type="ProviderServerError" if status == "ERROR" else None,
        error_message="boom" if status == "ERROR" else None,
        duration_ms=1.0,
    )


def test_rate_limit_and_concurrency_config_validation() -> None:
    """AC-1: RateLimitConfig and concurrency fields validate bounds and reject booleans."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "cfg-test",
            "defaults": {
                "concurrency": 4,
                "rate_limit": {"max_rate": 10.0, "time_period": 1.0},
            },
            "providers": [
                {
                    "id": "p1",
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "concurrency": 2,
                    "rate_limit": {"max_rate": 5.0},
                }
            ],
            "tests": [
                {
                    "id": "t1",
                    "prompt": "hi",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                }
            ],
        }
    )
    assert suite.defaults is not None
    assert suite.defaults.concurrency == 4
    assert suite.defaults.rate_limit is not None
    assert suite.defaults.rate_limit.time_period == 1.0
    assert suite.providers[0].concurrency == 2
    assert suite.providers[0].rate_limit is not None
    assert suite.providers[0].rate_limit.time_period == 60.0

    with pytest.raises(ValidationError):
        RateLimitConfig(max_rate=0.5)
    with pytest.raises(ValidationError):
        RateLimitConfig(max_rate=2.0, time_period=0.0)
    with pytest.raises(ValidationError):
        RateLimitConfig(max_rate=True)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_concurrency_controller_caps_global_and_per_provider() -> None:
    """AC-2: Global and per-provider semaphores bound concurrent in-flight tasks."""
    controller = ConcurrencyController(global_limit=3, provider_limits={"p1": 2, "p2": 2})
    total_active = 0
    max_total = 0
    per_provider_active = {"p1": 0, "p2": 0}
    max_per_provider = {"p1": 0, "p2": 0}
    entered_three = asyncio.Event()
    release_gate = asyncio.Event()

    async def worker(pid: str) -> None:
        nonlocal total_active, max_total
        async with controller.acquire(pid):
            total_active += 1
            per_provider_active[pid] += 1
            max_total = max(max_total, total_active)
            max_per_provider[pid] = max(max_per_provider[pid], per_provider_active[pid])
            if total_active == 3:
                entered_three.set()
            await release_gate.wait()
            per_provider_active[pid] -= 1
            total_active -= 1

    async with asyncio.TaskGroup() as tg:
        for pid in ["p1", "p2", "p1", "p2", "p1", "p2"]:
            tg.create_task(worker(pid))
        await asyncio.wait_for(entered_three.wait(), timeout=2.0)
        release_gate.set()

    assert max_total == 3
    assert max_per_provider["p1"] <= 2
    assert max_per_provider["p2"] <= 2


@pytest.mark.asyncio
async def test_concurrency_controller_per_provider_limit_does_not_starve_other_providers() -> None:
    """Acquiring per-provider semaphore before global avoids starving unrelated providers."""
    controller = ConcurrencyController(global_limit=2, provider_limits={"p1": 1, "p2": 2})
    p1_holding = asyncio.Event()
    p1_queued = asyncio.Event()
    p2_completed = asyncio.Event()

    async def p1_holder() -> None:
        async with controller.acquire("p1"):
            p1_holding.set()
            await asyncio.wait_for(p2_completed.wait(), timeout=2.0)

    async def p1_waiter() -> None:
        await asyncio.wait_for(p1_holding.wait(), timeout=2.0)
        p1_queued.set()
        async with controller.acquire("p1"):
            pass

    async def p2_runner() -> None:
        await asyncio.wait_for(p1_queued.wait(), timeout=2.0)
        # Yield once so p1_waiter is actively suspended on p1's semaphore.
        await asyncio.sleep(0)
        async with controller.acquire("p2"):
            p2_completed.set()

    async with asyncio.TaskGroup() as tg:
        tg.create_task(p1_holder())
        tg.create_task(p1_waiter())
        tg.create_task(p2_runner())

    assert p2_completed.is_set()


@pytest.mark.asyncio
async def test_rate_limiter_is_independent_per_provider() -> None:
    """AC-3: Throttling provider A does not block or delay provider B."""
    limiter = ProviderRateLimiter(
        provider_limits={
            "slow": RateLimitConfig(max_rate=1.0, time_period=60.0),
        }
    )
    await limiter.acquire("slow")
    assert limiter.has_limiter("slow")
    assert not limiter.has_limiter("fast")

    # Provider "fast" has no limiter and completes immediately even while "slow" is exhausted.
    await asyncio.wait_for(limiter.acquire("fast"), timeout=0.2)

    # A second acquire on "slow" blocks until capacity refills.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(limiter.acquire("slow"), timeout=0.05)


def test_retry_policy_transient_permanent_and_retry_after() -> None:
    """AC-4: RetryPolicy handles transient backoff, retry_after cap, and permanent errors."""
    rng = random.Random(42)
    policy = RetryPolicy(max_retries=3, base_delay=1.0, max_retry_delay=60.0, rng=rng)

    # Permanent errors are never retried.
    perm = policy.evaluate(ProviderAuthenticationError("bad key", provider="openai"), 0)
    assert not perm.should_retry
    assert perm.delay_seconds == 0.0
    assert perm.reason == "permanent_error"

    # Transient error uses bounded exponential backoff with jitter.
    d0 = policy.evaluate(ProviderServerError("503", provider="openai"), 0)
    d1 = policy.evaluate(ProviderServerError("503", provider="openai"), 1)
    assert d0.should_retry and 0.0 <= d0.delay_seconds <= 1.0
    assert d1.should_retry and 0.0 <= d1.delay_seconds <= 2.0

    # Honors retry_after when <= max_retry_delay.
    ra_ok = policy.evaluate(
        ProviderRateLimitError("429", retry_after=12.5, provider="openai"),
        0,
    )
    assert ra_ok.should_retry
    assert ra_ok.delay_seconds == 12.5

    # Rejects retry_after when > max_retry_delay.
    ra_too_long = policy.evaluate(
        ProviderRateLimitError("429", retry_after=120.0, provider="openai"),
        0,
    )
    assert not ra_too_long.should_retry
    assert ra_too_long.reason == "retry_after_exceeds_max_delay"

    # Exhausted retries at retry_index == max_retries.
    exhausted = policy.evaluate(ProviderServerError("503", provider="openai"), 3)
    assert not exhausted.should_retry
    assert exhausted.reason == "max_retries_exhausted"


def test_flaky_policy_early_stop_and_classification() -> None:
    """AC-5: FlakyPolicy stops early and classifies PASS, FLAKY, FAIL, and ERROR."""
    policy = FlakyPolicy(FlakyConfig(enabled=True, max_attempts=3, pass_threshold=2))

    # Attempt 1 PASS -> PASS immediately.
    a1_pass = [_make_attempt(1, "PASS")]
    assert policy.should_stop_early(a1_pass)
    assert policy.classify(a1_pass) == "PASS"

    # Attempt 1 FAIL, Attempt 2 PASS, Attempt 3 PASS -> FLAKY.
    flaky_attempts = [_make_attempt(1, "FAIL"), _make_attempt(2, "PASS")]
    assert not policy.should_stop_early(flaky_attempts)
    flaky_attempts.append(_make_attempt(3, "PASS"))
    assert policy.should_stop_early(flaky_attempts)
    assert policy.classify(flaky_attempts) == "FLAKY"

    # Attempt 1 FAIL, Attempt 2 FAIL -> cannot reach 2/3, stop early -> FAIL.
    fail_attempts = [_make_attempt(1, "FAIL"), _make_attempt(2, "FAIL")]
    assert policy.should_stop_early(fail_attempts)
    assert policy.classify(fail_attempts) == "FAIL"

    # Any ERROR aborts flaky retries -> ERROR.
    err_attempts = [_make_attempt(1, "FAIL"), _make_attempt(2, "ERROR")]
    assert policy.should_stop_early(err_attempts)
    assert policy.classify(err_attempts) == "ERROR"


def test_schedule_suite_deterministic_expansion() -> None:
    """AC-2: schedule_suite expands (test_case, provider) pairs in deterministic order."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "sched-test",
            "defaults": {"providers": ["p1", "p2"]},
            "providers": [
                {"id": "p1", "provider": "openai", "model": "gpt-4o-mini"},
                {"id": "p2", "provider": "anthropic", "model": "claude-3-5-sonnet"},
            ],
            "tests": [
                {"id": "t1", "prompt": "one", "assertions": [{"type": "valid_json"}]},
                {
                    "id": "t2",
                    "prompt": "two",
                    "providers": ["p2"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )
    items = schedule_suite(suite, strict_capabilities=True)
    assert [(i.index, i.test_case.id, i.provider_config.id) for i in items] == [
        (0, "t1", "p1"),
        (1, "t1", "p2"),
        (2, "t2", "p2"),
    ]
    assert all(i.request.strict_capabilities for i in items)


@pytest.mark.asyncio
async def test_concurrency_controller_validation_and_unlimited_acquire() -> None:
    """ConcurrencyController rejects non-positive limits and allows unconfigured acquires."""
    with pytest.raises(ValueError, match="global_limit"):
        ConcurrencyController(global_limit=0)
    with pytest.raises(ValueError, match="provider 'p1'"):
        ConcurrencyController(global_limit=2, provider_limits={"p1": 0})

    unlimited = ConcurrencyController(global_limit=None, provider_limits=None)
    async with unlimited.acquire("unconfigured"):
        pass


def test_retry_policy_validation_and_edge_branches() -> None:
    """RetryPolicy validates constructor bounds, clamps retry_after, and respects is_retryable."""
    with pytest.raises(ValueError, match="max_retries"):
        RetryPolicy(max_retries=-1)
    with pytest.raises(ValueError, match="base_delay"):
        RetryPolicy(max_retries=1, base_delay=-0.1)
    with pytest.raises(ValueError, match="max_retry_delay"):
        RetryPolicy(max_retries=1, max_retry_delay=-1.0)

    policy = RetryPolicy(max_retries=2, base_delay=1.0, max_retry_delay=10.0)

    # Negative retry_after on a transient error is clamped to 0.0.
    from promptguard.exceptions import ProviderTransientError

    neg_ra = policy.evaluate(
        ProviderRateLimitError("429", retry_after=-5.0, provider="openai"),
        0,
    )
    assert neg_ra.should_retry
    assert neg_ra.delay_seconds == 0.0
    assert neg_ra.reason == "retry_after_honored"

    # A ProviderTransientError subclass with is_retryable=False is not retried.
    class _NonRetryableTransient(ProviderTransientError):
        is_retryable = False

    non_retryable = policy.evaluate(_NonRetryableTransient("no retry", provider="openai"), 0)
    assert not non_retryable.should_retry
    assert non_retryable.reason == "permanent_error"


def test_flaky_policy_disabled_empty_and_early_pass_branches() -> None:
    """FlakyPolicy handles empty attempts, disabled config, and threshold reached mid-run."""
    enabled_policy = FlakyPolicy(FlakyConfig(enabled=True, max_attempts=3, pass_threshold=2))
    assert not enabled_policy.should_stop_early([])
    with pytest.raises(ValueError, match="zero attempts"):
        enabled_policy.classify([])

    # Attempt 1 FAIL, Attempt 2 PASS, Attempt 3 PASS -> FLAKY;
    # with max_attempts=4 and pass_threshold=2, Attempt 1 FAIL, 2 PASS, 3 PASS stops early.
    early_pass_policy = FlakyPolicy(FlakyConfig(enabled=True, max_attempts=4, pass_threshold=2))
    mid_attempts = [_make_attempt(1, "FAIL"), _make_attempt(2, "PASS"), _make_attempt(3, "PASS")]
    assert early_pass_policy.should_stop_early(mid_attempts)
    assert early_pass_policy.classify(mid_attempts) == "FLAKY"

    disabled_policy = FlakyPolicy(FlakyConfig(enabled=False, max_attempts=3, pass_threshold=2))
    assert disabled_policy.max_attempts == 1
    assert disabled_policy.should_stop_early([_make_attempt(1, "FAIL")])
    assert disabled_policy.classify([_make_attempt(1, "PASS")]) == "PASS"
    assert disabled_policy.classify([_make_attempt(1, "FAIL")]) == "FAIL"


def test_scheduler_error_branches_and_facade() -> None:
    """schedule_suite and TestScheduler raise SuiteValidationError on missing/unknown providers."""
    from promptguard.config import ProviderConfig, TestCaseConfig
    from promptguard.core.scheduler import TestScheduler
    from promptguard.exceptions import SuiteValidationError

    p1 = ProviderConfig(id="p1", provider="openai", model="gpt-4o-mini")
    t_no_providers = TestCaseConfig.model_construct(
        id="t_missing",
        prompt="hi",
        providers=None,
        assertions=[],
    )
    suite_no_providers = TestSuiteConfig.model_construct(
        version="1",
        name="missing-providers",
        defaults=None,
        providers=[p1],
        tests=[t_no_providers],
    )
    with pytest.raises(SuiteValidationError, match="no target providers"):
        schedule_suite(suite_no_providers)

    t_unknown = TestCaseConfig.model_construct(
        id="t_unknown",
        prompt="hi",
        providers=["does-not-exist"],
        assertions=[],
    )
    suite_unknown = TestSuiteConfig.model_construct(
        version="1",
        name="unknown-provider",
        defaults=None,
        providers=[p1],
        tests=[t_unknown],
    )
    with pytest.raises(SuiteValidationError, match="unknown provider id"):
        TestScheduler().schedule(suite_unknown)


@pytest.mark.parametrize(
    "import_stmt",
    [
        "import promptguard.providers",
        "import promptguard.execution",
        "import promptguard.providers; import promptguard.core",
        "import promptguard.execution; from promptguard.core import SuiteRunner",
    ],
)
def test_submodule_import_order_has_no_circular_import(import_stmt: str) -> None:
    """Importing providers or execution before core works in a fresh Python process."""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", import_stmt],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
