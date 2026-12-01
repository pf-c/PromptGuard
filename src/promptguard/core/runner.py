"""Concurrent suite orchestration with TaskGroup, fail-fast, and clean teardown."""

from __future__ import annotations

import asyncio
import time

from promptguard.assertions.base import evaluate_assertions
from promptguard.config import RateLimitConfig, TestSuiteConfig
from promptguard.core.context import AssertionEvaluator, ExecutionContext
from promptguard.core.executor import TestExecutor
from promptguard.core.models import SuiteExecutionResult, TestExecutionResult
from promptguard.core.scheduler import ScheduledWorkItem, schedule_suite
from promptguard.execution.concurrency import ConcurrencyController
from promptguard.execution.rate_limiter import ProviderRateLimiter
from promptguard.providers.base import BaseProviderAdapter
from promptguard.providers.registry import ProviderRegistry

DEFAULT_GLOBAL_CONCURRENCY = 10


class SuiteRunner:
    """Orchestrates concurrent execution of a validated TestSuiteConfig."""

    def __init__(
        self,
        *,
        retry_base_delay: float = 1.0,
        max_retry_delay: float = 60.0,
    ) -> None:
        self.retry_base_delay = retry_base_delay
        self.max_retry_delay = max_retry_delay

    async def run(
        self,
        suite: TestSuiteConfig,
        *,
        evaluator: AssertionEvaluator | None = None,
        registry: ProviderRegistry | None = None,
        fail_fast: bool = False,
        strict_capabilities: bool = False,
    ) -> SuiteExecutionResult:
        """Validate capabilities, execute all scheduled work items, and clean up resources."""
        suite_start = time.perf_counter()
        owned_registry = registry is None
        active_registry = registry if registry is not None else ProviderRegistry()

        try:
            work_items = schedule_suite(suite, strict_capabilities=strict_capabilities)
            adapters: dict[str, BaseProviderAdapter] = {}
            for item in work_items:
                pid = item.provider_config.id
                adapter = adapters.get(pid)
                if adapter is None:
                    adapter = active_registry.get_adapter(item.provider_config)
                    adapters[pid] = adapter
                adapter.validate_request(item.request)

            global_limit = (
                suite.defaults.concurrency
                if suite.defaults is not None and suite.defaults.concurrency is not None
                else DEFAULT_GLOBAL_CONCURRENCY
            )
            provider_concurrency = {
                provider.id: provider.concurrency
                for provider in suite.providers
                if provider.concurrency is not None
            }

            default_rate_limit = suite.defaults.rate_limit if suite.defaults is not None else None
            provider_rate_limits: dict[str, RateLimitConfig] = {}
            for provider in suite.providers:
                effective_limit = (
                    provider.rate_limit if provider.rate_limit is not None else default_rate_limit
                )
                if effective_limit is not None:
                    provider_rate_limits[provider.id] = effective_limit

            concurrency = ConcurrencyController(
                global_limit=global_limit,
                provider_limits=provider_concurrency,
            )
            rate_limiter = ProviderRateLimiter(provider_limits=provider_rate_limits)
            context = ExecutionContext(
                registry=active_registry,
                concurrency=concurrency,
                rate_limiter=rate_limiter,
                evaluator=evaluator if evaluator is not None else evaluate_assertions,
                retry_base_delay=self.retry_base_delay,
                max_retry_delay=self.max_retry_delay,
            )

            executor = TestExecutor()
            results: list[TestExecutionResult | None] = [None] * len(work_items)
            aborted = False
            tasks: list[asyncio.Task[None]] = []

            async def _run_item(item: ScheduledWorkItem) -> None:
                result = await executor.execute_one(
                    item,
                    adapters[item.provider_config.id],
                    context,
                )
                results[item.index] = result
                if fail_fast and result.status in ("ERROR", "FAIL"):
                    nonlocal aborted
                    aborted = True
                    current_task = asyncio.current_task()
                    for sibling in tasks:
                        if sibling is not current_task and not sibling.done():
                            sibling.cancel()

            async with asyncio.TaskGroup() as tg:
                for item in work_items:
                    tasks.append(tg.create_task(_run_item(item)))

            ordered_results: list[TestExecutionResult] = []
            for idx, item in enumerate(work_items):
                item_result = results[idx]
                if item_result is None:
                    item_result = TestExecutionResult(
                        test_id=item.test_case.id,
                        provider_id=item.provider_config.id,
                        provider=item.provider_config.provider,
                        model=item.provider_config.model,
                        status="SKIPPED",
                        attempts=(),
                        final_response=None,
                        duration_ms=0.0,
                    )
                ordered_results.append(item_result)

            return SuiteExecutionResult(
                suite_name=suite.name,
                results=tuple(ordered_results),
                total_duration_ms=(time.perf_counter() - suite_start) * 1000.0,
                aborted=aborted,
            )
        finally:
            if owned_registry:
                await active_registry.aclose()
