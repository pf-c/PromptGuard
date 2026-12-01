"""Integration tests for SuiteRunner, TestExecutor, cancellation, and cleanup."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from promptguard.cli import app
from promptguard.config import ProviderConfig, TestCaseConfig, TestSuiteConfig
from promptguard.core.models import EvaluationOutcome, ExitCode
from promptguard.core.runner import SuiteRunner
from promptguard.exceptions import (
    ConfigurationError,
    PromptGuardError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderUnsupportedCapabilityError,
)
from promptguard.providers.base import (
    BaseProviderAdapter,
    NormalizedRequest,
    NormalizedResponse,
    TokenUsage,
)
from promptguard.providers.registry import ProviderRegistry


@pytest.fixture(autouse=True)
def _isolate_ci_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent live CI environment variables from triggering CI output during unrelated tests."""
    for var in ("GITHUB_ACTIONS", "GITLAB_CI", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(var, raising=False)


class FakeAdapter(BaseProviderAdapter):
    """Deterministic fake provider adapter for integration testing."""

    provider_name = "openai"
    default_env_var = "OPENAI_API_KEY"

    def __init__(
        self,
        config: ProviderConfig,
        handler: Callable[[NormalizedRequest], Any],
    ) -> None:
        super().__init__(config, client=object())
        self._handler = handler
        self.closed = False

    def _init_client(self, api_key: str) -> Any:
        del api_key
        return object()

    async def execute(self, request: NormalizedRequest) -> NormalizedResponse:
        result = self._handler(request)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    async def aclose(self) -> None:
        self.closed = True


def _ok_response(request: NormalizedRequest, text: str = "ok") -> NormalizedResponse:
    return NormalizedResponse(
        text=text,
        provider=request.provider,
        model=request.model,
        usage=TokenUsage(input_tokens=4, output_tokens=2, total_tokens=6),
        latency_ms=5.0,
        request_id=f"req-{request.test_id}-{request.provider_id}",
        finish_reason="stop",
    )


def _make_registry_with_adapters(adapters: dict[str, FakeAdapter]) -> ProviderRegistry:
    registry = ProviderRegistry()
    for pid, adapter in adapters.items():
        registry._cached_adapters[(pid, None)] = adapter
        registry._managed_adapters.append(adapter)
    return registry


@pytest.mark.asyncio
async def test_suite_runner_concurrent_dispatch_and_cleanup() -> None:
    """AC-2, AC-7: SuiteRunner runs pairs concurrently and preserves deterministic order."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "concurrent-suite",
            "defaults": {"providers": ["p1", "p2"], "concurrency": 4},
            "providers": [
                {"id": "p1", "provider": "openai", "model": "gpt-4o-mini"},
                {"id": "p2", "provider": "openai", "model": "gpt-4o"},
            ],
            "tests": [
                {"id": "t1", "prompt": "p1", "assertions": [{"type": "valid_json"}]},
                {"id": "t2", "prompt": "p2", "assertions": [{"type": "valid_json"}]},
            ],
        }
    )

    p1_started = asyncio.Event()
    p2_started = asyncio.Event()

    async def handle_p1(req: NormalizedRequest) -> NormalizedResponse:
        p1_started.set()
        await asyncio.wait_for(p2_started.wait(), timeout=2.0)
        return _ok_response(req, '{"provider": "p1"}')

    async def handle_p2(req: NormalizedRequest) -> NormalizedResponse:
        p2_started.set()
        await asyncio.wait_for(p1_started.wait(), timeout=2.0)
        return _ok_response(req, '{"provider": "p2"}')

    a1 = FakeAdapter(suite.providers[0], handle_p1)
    a2 = FakeAdapter(suite.providers[1], handle_p2)
    registry = _make_registry_with_adapters({"p1": a1, "p2": a2})

    runner = SuiteRunner(retry_base_delay=0.0)
    result = await runner.run(suite, registry=registry)

    assert not result.aborted
    assert [(r.test_id, r.provider_id, r.status) for r in result.results] == [
        ("t1", "p1", "PASS"),
        ("t1", "p2", "PASS"),
        ("t2", "p1", "PASS"),
        ("t2", "p2", "PASS"),
    ]
    # Caller-provided registry is not closed by SuiteRunner.
    assert not a1.closed
    assert not a2.closed


@pytest.mark.asyncio
async def test_suite_runner_api_retry_and_flaky_separation() -> None:
    """AC-4, AC-5: Transient API retries stay inside a single flaky attempt."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "retry-flaky-suite",
            "defaults": {
                "max_retries": 2,
                "flaky": {"enabled": True, "max_attempts": 3, "pass_threshold": 2},
            },
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t1",
                    "prompt": "hello",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                }
            ],
        }
    )

    call_count = 0

    def handle(req: NormalizedRequest) -> NormalizedResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise ProviderRateLimitError("rate limited", retry_after=0.0, provider="openai")
        return _ok_response(req, f"resp-{call_count}")

    eval_count = 0

    def evaluator(test_case: TestCaseConfig, response: NormalizedResponse) -> EvaluationOutcome:
        del test_case, response
        nonlocal eval_count
        eval_count += 1
        # Fail attempt 1, pass attempts 2 and 3.
        return EvaluationOutcome(passed=(eval_count >= 2))

    adapter = FakeAdapter(suite.providers[0], handle)
    registry = _make_registry_with_adapters({"p1": adapter})

    runner = SuiteRunner(retry_base_delay=0.0)
    result = await runner.run(suite, evaluator=evaluator, registry=registry)

    assert len(result.results) == 1
    item = result.results[0]
    assert item.status == "FLAKY"
    assert len(item.attempts) == 3
    assert item.attempts[0].api_attempts == 2
    assert item.attempts[0].status == "FAIL"
    assert item.attempts[1].api_attempts == 1
    assert item.attempts[1].status == "PASS"
    assert item.attempts[2].api_attempts == 1
    assert item.attempts[2].status == "PASS"


@pytest.mark.asyncio
async def test_suite_runner_permanent_error_and_retry_after_cap() -> None:
    """AC-4, AC-6: Permanent errors and oversized retry_after fail fast without sleeping."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "error-suite",
            "defaults": {"max_retries": 3},
            "providers": [
                {"id": "p_auth", "provider": "openai", "model": "gpt-4o-mini"},
                {"id": "p_rl", "provider": "openai", "model": "gpt-4o-mini"},
            ],
            "tests": [
                {
                    "id": "t_auth",
                    "prompt": "hi",
                    "providers": ["p_auth"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_rl",
                    "prompt": "hi",
                    "providers": ["p_rl"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    auth_calls = 0
    rl_calls = 0

    def handle_auth(req: NormalizedRequest) -> NormalizedResponse:
        del req
        nonlocal auth_calls
        auth_calls += 1
        raise ProviderAuthenticationError("invalid key", provider="openai")

    def handle_rl(req: NormalizedRequest) -> NormalizedResponse:
        del req
        nonlocal rl_calls
        rl_calls += 1
        raise ProviderRateLimitError("429", retry_after=120.0, provider="openai")

    registry = _make_registry_with_adapters(
        {
            "p_auth": FakeAdapter(suite.providers[0], handle_auth),
            "p_rl": FakeAdapter(suite.providers[1], handle_rl),
        }
    )
    runner = SuiteRunner(retry_base_delay=0.0, max_retry_delay=60.0)
    result = await asyncio.wait_for(runner.run(suite, registry=registry), timeout=1.0)

    assert auth_calls == 1
    assert rl_calls == 1
    assert [r.status for r in result.results] == ["ERROR", "ERROR"]
    assert result.results[0].attempts[0].error_type == "ProviderAuthenticationError"
    assert result.results[1].attempts[0].error_type == "ProviderRateLimitError"


@pytest.mark.asyncio
async def test_suite_runner_fail_fast_skips_pending_items() -> None:
    """AC-6: fail_fast cancels sibling tasks and marks uncompleted items SKIPPED."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "fail-fast-suite",
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t_fail",
                    "prompt": "fail",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_slow",
                    "prompt": "slow",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    slow_started = asyncio.Event()
    never_finish = asyncio.Event()

    async def handle(req: NormalizedRequest) -> NormalizedResponse:
        if req.test_id == "t_slow":
            slow_started.set()
            await never_finish.wait()
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        raise ProviderAuthenticationError("boom", provider="openai")

    adapter = FakeAdapter(suite.providers[0], handle)
    registry = _make_registry_with_adapters({"p1": adapter})

    runner = SuiteRunner(retry_base_delay=0.0)
    result = await asyncio.wait_for(
        runner.run(suite, registry=registry, fail_fast=True),
        timeout=2.0,
    )

    assert result.aborted is True
    assert [(r.test_id, r.status) for r in result.results] == [
        ("t_fail", "ERROR"),
        ("t_slow", "SKIPPED"),
    ]


@pytest.mark.asyncio
async def test_suite_runner_cancellation_closes_owned_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-7: External CancelledError propagates and owned registry.aclose() is awaited."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "cancel-suite",
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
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

    entered = asyncio.Event()
    never_finish = asyncio.Event()

    async def handle(req: NormalizedRequest) -> NormalizedResponse:
        del req
        entered.set()
        await never_finish.wait()
        raise AssertionError("unreachable")

    adapter = FakeAdapter(suite.providers[0], handle)

    class _OwnedRegistry(ProviderRegistry):
        def get_adapter(
            self,
            config: ProviderConfig,
            *,
            api_key: str | None = None,
            client: Any | None = None,
        ) -> BaseProviderAdapter:
            del config, api_key, client
            self._managed_adapters.append(adapter)
            return adapter

    monkeypatch.setattr("promptguard.core.runner.ProviderRegistry", _OwnedRegistry)

    runner = SuiteRunner()
    task = asyncio.create_task(runner.run(suite))
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert adapter.closed is True


@pytest.mark.asyncio
async def test_suite_runner_strict_capabilities_rejects_seed_upfront() -> None:
    """AC-2: strict_capabilities=True fails upfront before dispatching requests."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "strict-cap-suite",
            "providers": [
                {
                    "id": "claude",
                    "provider": "anthropic",
                    "model": "claude-3-5-sonnet",
                    "parameters": {"seed": 7},
                }
            ],
            "tests": [
                {
                    "id": "t1",
                    "prompt": "hi",
                    "providers": ["claude"],
                    "assertions": [{"type": "valid_json"}],
                }
            ],
        }
    )

    class _FakeAnthropic(FakeAdapter):
        provider_name = "anthropic"
        default_env_var = "ANTHROPIC_API_KEY"

    dispatched = False

    def handle(req: NormalizedRequest) -> NormalizedResponse:
        del req
        nonlocal dispatched
        dispatched = True
        raise AssertionError("should not dispatch")

    adapter = _FakeAnthropic(suite.providers[0], handle)
    registry = _make_registry_with_adapters({"claude": adapter})

    runner = SuiteRunner()
    with pytest.raises(ProviderUnsupportedCapabilityError):
        await runner.run(suite, registry=registry, strict_capabilities=True)

    assert dispatched is False


@pytest.mark.asyncio
async def test_suite_runner_concurrency_wiring_caps_global_and_per_provider() -> None:
    """AC-1, AC-2: SuiteRunner wires defaults.concurrency and provider.concurrency."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "concurrency-wiring-suite",
            "defaults": {"providers": ["p1", "p2"], "concurrency": 3},
            "providers": [
                {"id": "p1", "provider": "openai", "model": "gpt-4o-mini", "concurrency": 1},
                {"id": "p2", "provider": "openai", "model": "gpt-4o", "concurrency": 2},
            ],
            "tests": [
                {"id": "t1", "prompt": "1", "assertions": [{"type": "valid_json"}]},
                {"id": "t2", "prompt": "2", "assertions": [{"type": "valid_json"}]},
                {"id": "t3", "prompt": "3", "assertions": [{"type": "valid_json"}]},
            ],
        }
    )

    in_flight_total = 0
    max_total = 0
    in_flight_by_provider = {"p1": 0, "p2": 0}
    max_by_provider = {"p1": 0, "p2": 0}

    async def handle(req: NormalizedRequest) -> NormalizedResponse:
        nonlocal in_flight_total, max_total
        in_flight_total += 1
        in_flight_by_provider[req.provider_id] += 1
        max_total = max(max_total, in_flight_total)
        max_by_provider[req.provider_id] = max(
            max_by_provider[req.provider_id],
            in_flight_by_provider[req.provider_id],
        )
        try:
            await asyncio.sleep(0.02)
            return _ok_response(req, '{"ok": true}')
        finally:
            in_flight_by_provider[req.provider_id] -= 1
            in_flight_total -= 1

    registry = _make_registry_with_adapters(
        {
            "p1": FakeAdapter(suite.providers[0], handle),
            "p2": FakeAdapter(suite.providers[1], handle),
        }
    )

    runner = SuiteRunner(retry_base_delay=0.0)
    result = await asyncio.wait_for(runner.run(suite, registry=registry), timeout=2.0)

    assert len(result.results) == 6
    assert all(r.status == "PASS" for r in result.results)
    assert max_total <= 3
    assert max_by_provider["p1"] == 1
    assert max_by_provider["p2"] == 2


@pytest.mark.asyncio
async def test_suite_runner_rate_limit_wiring_and_provider_override() -> None:
    """AC-3: SuiteRunner wires defaults.rate_limit and allows per-provider overrides."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "rate-limit-wiring-suite",
            "defaults": {
                "providers": ["p_slow", "p_fast"],
                "rate_limit": {"max_rate": 1.0, "time_period": 60.0},
            },
            "providers": [
                {"id": "p_slow", "provider": "openai", "model": "gpt-4o-mini"},
                {
                    "id": "p_fast",
                    "provider": "openai",
                    "model": "gpt-4o",
                    "rate_limit": {"max_rate": 100.0, "time_period": 1.0},
                },
            ],
            "tests": [
                {"id": "t1", "prompt": "1", "assertions": [{"type": "valid_json"}]},
                {"id": "t2", "prompt": "2", "assertions": [{"type": "valid_json"}]},
            ],
        }
    )

    calls = {"p_slow": 0, "p_fast": 0}
    fast_done = asyncio.Event()
    slow_first_done = asyncio.Event()

    def handle(req: NormalizedRequest) -> NormalizedResponse:
        calls[req.provider_id] += 1
        if req.provider_id == "p_slow" and calls["p_slow"] == 1:
            slow_first_done.set()
        if req.provider_id == "p_fast" and calls["p_fast"] == 2:
            fast_done.set()
        return _ok_response(req)

    registry = _make_registry_with_adapters(
        {
            "p_slow": FakeAdapter(suite.providers[0], handle),
            "p_fast": FakeAdapter(suite.providers[1], handle),
        }
    )

    runner = SuiteRunner(retry_base_delay=0.0)
    task = asyncio.create_task(runner.run(suite, registry=registry))
    try:
        await asyncio.wait_for(fast_done.wait(), timeout=1.0)
        await asyncio.wait_for(slow_first_done.wait(), timeout=1.0)
        # Allow any unthrottled work to run if p_slow were not rate-limited.
        await asyncio.sleep(0.02)
        assert calls["p_fast"] == 2
        assert calls["p_slow"] == 1
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_suite_runner_transient_retry_exhaustion() -> None:
    """AC-4: Exhausting transient API retries records ERROR with total api_attempts."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "retry-exhaustion-suite",
            "defaults": {"max_retries": 2},
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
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

    call_count = 0

    def handle(req: NormalizedRequest) -> NormalizedResponse:
        del req
        nonlocal call_count
        call_count += 1
        raise ProviderServerError("upstream 503", provider="openai")

    registry = _make_registry_with_adapters({"p1": FakeAdapter(suite.providers[0], handle)})
    runner = SuiteRunner(retry_base_delay=0.0)
    result = await runner.run(suite, registry=registry)

    assert call_count == 3
    item = result.results[0]
    assert item.status == "ERROR"
    assert item.final_response is None
    assert len(item.attempts) == 1
    assert item.attempts[0].api_attempts == 3
    assert item.attempts[0].status == "ERROR"
    assert item.attempts[0].error_type == "ProviderServerError"


@pytest.mark.asyncio
async def test_suite_runner_flaky_fail_and_error_paths() -> None:
    """AC-5: Flaky stops early on unrecoverable FAIL and aborts immediately on ERROR."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "flaky-paths-suite",
            "defaults": {
                "flaky": {"enabled": True, "max_attempts": 3, "pass_threshold": 2},
            },
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t_flaky_fail",
                    "prompt": "fail",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_flaky_error",
                    "prompt": "err",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    calls: dict[str, int] = {"t_flaky_fail": 0, "t_flaky_error": 0}

    def handle(req: NormalizedRequest) -> NormalizedResponse:
        calls[req.test_id] += 1
        if req.test_id == "t_flaky_error" and calls[req.test_id] == 2:
            raise ProviderAuthenticationError("revoked", provider="openai")
        return _ok_response(req, f"{req.test_id}-{calls[req.test_id]}")

    def evaluator(test_case: TestCaseConfig, response: NormalizedResponse) -> EvaluationOutcome:
        del test_case, response
        return EvaluationOutcome(passed=False, failure_reason="bad output")

    registry = _make_registry_with_adapters({"p1": FakeAdapter(suite.providers[0], handle)})
    runner = SuiteRunner(retry_base_delay=0.0)
    result = await runner.run(suite, evaluator=evaluator, registry=registry)

    fail_res, err_res = result.results
    assert fail_res.status == "FAIL"
    assert len(fail_res.attempts) == 2
    assert [a.status for a in fail_res.attempts] == ["FAIL", "FAIL"]
    assert fail_res.final_response is not None

    assert err_res.status == "ERROR"
    assert len(err_res.attempts) == 2
    assert [a.status for a in err_res.attempts] == ["FAIL", "ERROR"]
    assert err_res.attempts[1].error_type == "ProviderAuthenticationError"
    assert err_res.final_response is not None
    assert err_res.final_response.text == "t_flaky_error-1"


@pytest.mark.asyncio
async def test_suite_runner_fail_fast_on_fail_and_disabled_mode() -> None:
    """AC-6: fail_fast=True aborts on FAIL; fail_fast=False lets all items finish."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "fail-fast-variants",
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t_bad",
                    "prompt": "bad",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_slow",
                    "prompt": "slow",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    slow_started = asyncio.Event()
    never_finish = asyncio.Event()

    async def handle_fail_fast(req: NormalizedRequest) -> NormalizedResponse:
        if req.test_id == "t_slow":
            slow_started.set()
            await never_finish.wait()
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        return _ok_response(req, "not-valid")

    def eval_fail(test_case: TestCaseConfig, response: NormalizedResponse) -> EvaluationOutcome:
        del response
        return EvaluationOutcome(passed=(test_case.id != "t_bad"))

    runner = SuiteRunner(retry_base_delay=0.0)
    res_ff = await asyncio.wait_for(
        runner.run(
            suite,
            evaluator=eval_fail,
            registry=_make_registry_with_adapters(
                {"p1": FakeAdapter(suite.providers[0], handle_fail_fast)}
            ),
            fail_fast=True,
        ),
        timeout=2.0,
    )
    assert res_ff.aborted is True
    assert [(r.test_id, r.status) for r in res_ff.results] == [
        ("t_bad", "FAIL"),
        ("t_slow", "SKIPPED"),
    ]

    bad_done = asyncio.Event()

    async def handle_no_ff(req: NormalizedRequest) -> NormalizedResponse:
        if req.test_id == "t_bad":
            try:
                raise ProviderAuthenticationError("bad", provider="openai")
            finally:
                bad_done.set()
        await asyncio.wait_for(bad_done.wait(), timeout=2.0)
        return _ok_response(req, '{"ok": true}')

    res_no_ff = await asyncio.wait_for(
        runner.run(
            suite,
            registry=_make_registry_with_adapters(
                {"p1": FakeAdapter(suite.providers[0], handle_no_ff)}
            ),
            fail_fast=False,
        ),
        timeout=2.0,
    )
    assert res_no_ff.aborted is False
    assert [(r.test_id, r.status) for r in res_no_ff.results] == [
        ("t_bad", "ERROR"),
        ("t_slow", "PASS"),
    ]


@pytest.mark.asyncio
async def test_suite_runner_external_cancel_during_fail_fast_draining_unowned_registry() -> None:
    """External cancel/timeout propagate during fail_fast draining (owned_registry=False)."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "cancel-during-drain",
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t_fail",
                    "prompt": "f",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_slow",
                    "prompt": "s",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    slow_started = asyncio.Event()
    draining = asyncio.Event()

    async def handle(req: NormalizedRequest) -> NormalizedResponse:
        if req.test_id == "t_slow":
            slow_started.set()
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                draining.set()
                await asyncio.sleep(10.0)
                raise
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        raise ProviderAuthenticationError("boom", provider="openai")

    registry = _make_registry_with_adapters({"p1": FakeAdapter(suite.providers[0], handle)})
    runner = SuiteRunner(retry_base_delay=0.0)

    task = asyncio.create_task(runner.run(suite, registry=registry, fail_fast=True))
    await asyncio.wait_for(draining.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    draining.clear()
    slow_started.clear()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(runner.run(suite, registry=registry, fail_fast=True), timeout=0.05)


@pytest.mark.asyncio
async def test_suite_runner_external_cancel_during_fail_fast_draining_closes_all_owned_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """External cancellation during fail_fast draining still closes every owned adapter cleanly."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "cancel-drain-owned",
            "defaults": {"providers": ["p1", "p2"]},
            "providers": [
                {"id": "p1", "provider": "openai", "model": "gpt-4o-mini"},
                {"id": "p2", "provider": "openai", "model": "gpt-4o"},
            ],
            "tests": [
                {
                    "id": "t_fail",
                    "prompt": "f",
                    "providers": ["p1"],
                    "assertions": [{"type": "valid_json"}],
                },
                {
                    "id": "t_slow",
                    "prompt": "s",
                    "providers": ["p2"],
                    "assertions": [{"type": "valid_json"}],
                },
            ],
        }
    )

    slow_started = asyncio.Event()
    draining = asyncio.Event()

    class _AsyncCloseAdapter(FakeAdapter):
        async def aclose(self) -> None:
            await asyncio.sleep(0.01)
            self.closed = True

    async def handle_p1(req: NormalizedRequest) -> NormalizedResponse:
        del req
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        raise ProviderAuthenticationError("boom", provider="openai")

    async def handle_p2(req: NormalizedRequest) -> NormalizedResponse:
        del req
        slow_started.set()
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            draining.set()
            await asyncio.sleep(10.0)
            raise

    a1 = _AsyncCloseAdapter(suite.providers[0], handle_p1)
    a2 = _AsyncCloseAdapter(suite.providers[1], handle_p2)
    adapter_map = {"p1": a1, "p2": a2}

    class _OwnedRegistry(ProviderRegistry):
        def get_adapter(
            self,
            config: ProviderConfig,
            *,
            api_key: str | None = None,
            client: Any | None = None,
        ) -> BaseProviderAdapter:
            del api_key, client
            adapter = adapter_map[config.id]
            if adapter not in self._managed_adapters:
                self._managed_adapters.append(adapter)
            return adapter

    monkeypatch.setattr("promptguard.core.runner.ProviderRegistry", _OwnedRegistry)

    runner = SuiteRunner(retry_base_delay=0.0)
    task = asyncio.create_task(runner.run(suite, fail_fast=True))
    await asyncio.wait_for(draining.wait(), timeout=2.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert a1.closed is True
    assert a2.closed is True


def test_cli_run_end_to_end_fail_fast_and_error_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-8: CLI `run` forwards flags end-to-end and maps exceptions to deterministic exit codes."""
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(
        """
version: "1"
name: "cli-e2e-suite"
providers:
  - id: "p1"
    provider: "openai"
    model: "gpt-4o-mini"
tests:
  - id: "t1"
    prompt: "one"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
  - id: "t2"
    prompt: "two"
    providers: ["p1"]
    assertions:
      - type: "valid_json"
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setenv("PROMPTGUARD_DB", str(tmp_path / "runner-cli.db"))
    cli_runner = CliRunner()

    class _OwnedRegistry(ProviderRegistry):
        def get_adapter(
            self,
            config: ProviderConfig,
            *,
            api_key: str | None = None,
            client: Any | None = None,
        ) -> BaseProviderAdapter:
            del api_key, client

            def _handle(req: NormalizedRequest) -> Any:
                if req.test_id == "t1":
                    raise ProviderAuthenticationError("bad key", provider="openai")

                async def _slow_t2() -> NormalizedResponse:
                    await asyncio.sleep(10.0)
                    return _ok_response(req)

                return _slow_t2()

            adapter = FakeAdapter(config, _handle)
            self._managed_adapters.append(adapter)
            return adapter

    forwarded_calls: list[dict[str, bool]] = []
    orig_run = SuiteRunner.run

    async def _spy_run(
        self: SuiteRunner,
        suite: TestSuiteConfig,
        *,
        evaluator: Any = None,
        registry: ProviderRegistry | None = None,
        fail_fast: bool = False,
        strict_capabilities: bool = False,
    ) -> Any:
        forwarded_calls.append(
            {"fail_fast": fail_fast, "strict_capabilities": strict_capabilities}
        )
        return await orig_run(
            self,
            suite,
            evaluator=evaluator,
            registry=registry,
            fail_fast=fail_fast,
            strict_capabilities=strict_capabilities,
        )

    monkeypatch.setattr("promptguard.core.runner.ProviderRegistry", _OwnedRegistry)
    monkeypatch.setattr(SuiteRunner, "run", _spy_run)
    res_ff = cli_runner.invoke(app, ["run", str(suite_path), "--fail-fast"])
    assert res_ff.exit_code == int(ExitCode.PROVIDER_ERROR)
    assert "cli-e2e-suite" in res_ff.output
    assert "ERROR" in res_ff.output
    assert "SKIPPED" in res_ff.output
    assert forwarded_calls == [{"fail_fast": True, "strict_capabilities": False}]

    for exc, expected_code in [
        (
            ProviderUnsupportedCapabilityError("no seed", provider="anthropic"),
            ExitCode.CONFIG_ERROR,
        ),
        (ConfigurationError("bad config"), ExitCode.CONFIG_ERROR),
        (PromptGuardError("framework err"), ExitCode.INTERNAL_ERROR),
        (RuntimeError("unexpected"), ExitCode.INTERNAL_ERROR),
    ]:

        async def _raise(
            self: SuiteRunner,
            suite: object,
            *,
            _exc: Exception = exc,
            **kwargs: object,
        ) -> Any:
            del self, suite, kwargs
            raise _exc

        monkeypatch.setattr(SuiteRunner, "run", _raise)
        res_err = cli_runner.invoke(app, ["run", str(suite_path)])
        assert res_err.exit_code == int(expected_code)


@pytest.mark.asyncio
async def test_suite_runner_default_evaluator_and_flaky_retries() -> None:
    """AC-7: SuiteRunner.run uses evaluate_assertions by default and triggers FlakyPolicy."""
    suite = TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": "default-evaluator-suite",
            "providers": [{"id": "p1", "provider": "openai", "model": "gpt-4o-mini"}],
            "tests": [
                {
                    "id": "t_flaky_json",
                    "prompt": "Return JSON status",
                    "providers": ["p1"],
                    "flaky": {"enabled": True, "max_attempts": 3, "pass_threshold": 2},
                    "assertions": [
                        {"type": "valid_json", "weight": 2.0},
                        {"type": "json_path_exists", "path": "$.status", "weight": 1.0},
                        {
                            "type": "contains",
                            "value": "optional_note",
                            "severity": "warning",
                            "weight": 1.0,
                        },
                    ],
                }
            ],
        }
    )

    call_count = 0

    async def handle(req: NormalizedRequest) -> NormalizedResponse:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return _ok_response(req, "not json at all")
        return _ok_response(req, '{"status": "ok"}')

    registry = _make_registry_with_adapters({"p1": FakeAdapter(suite.providers[0], handle)})
    runner = SuiteRunner(retry_base_delay=0.0)
    result = await runner.run(suite, registry=registry)

    assert call_count == 3
    assert len(result.results) == 1
    test_res = result.results[0]
    assert test_res.status == "FLAKY"
    assert [attempt.status for attempt in test_res.attempts] == ["FAIL", "PASS", "PASS"]

    first_eval = test_res.attempts[0].evaluation
    assert first_eval is not None
    assert first_eval.passed is False
    assert first_eval.score == pytest.approx(0.0)
    assert len(first_eval.assertion_results) == 3

    second_eval = test_res.attempts[1].evaluation
    assert second_eval is not None
    assert second_eval.passed is True
    assert second_eval.score == pytest.approx(0.75)
    assert [r.passed for r in second_eval.assertion_results] == [True, True, False]

