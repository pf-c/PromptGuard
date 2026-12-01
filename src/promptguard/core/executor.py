"""Single work-item execution with separate API retry and flaky retry loops."""

from __future__ import annotations

import asyncio
import time
from typing import Literal

from promptguard.core.context import ExecutionContext
from promptguard.core.models import AttemptRecord, EvaluationOutcome, TestExecutionResult
from promptguard.core.scheduler import ScheduledWorkItem
from promptguard.exceptions import ProviderError
from promptguard.execution.flaky import FlakyPolicy
from promptguard.execution.retry import RetryPolicy
from promptguard.providers.base import BaseProviderAdapter, NormalizedResponse


class TestExecutor:
    """Executes a single ScheduledWorkItem through a provider adapter."""

    async def execute_one(
        self,
        work_item: ScheduledWorkItem,
        adapter: BaseProviderAdapter,
        context: ExecutionContext,
    ) -> TestExecutionResult:
        """Run flaky attempts, API retries, rate limiting, concurrency, and evaluation."""
        item_start = time.perf_counter()
        flaky_policy = FlakyPolicy(work_item.resolved.flaky)
        retry_policy = RetryPolicy(
            max_retries=work_item.resolved.max_retries,
            base_delay=context.retry_base_delay,
            max_retry_delay=context.max_retry_delay,
        )

        attempts: list[AttemptRecord] = []
        provider_id = work_item.provider_config.id

        for attempt_number in range(1, flaky_policy.max_attempts + 1):
            attempt_start = time.perf_counter()
            api_attempts = 0
            retry_index = 0
            response: NormalizedResponse | None = None
            last_error: ProviderError | None = None

            while True:
                await context.rate_limiter.acquire(provider_id)
                api_attempts += 1
                try:
                    async with context.concurrency.acquire(provider_id):
                        response = await adapter.execute(work_item.request)
                    break
                except asyncio.CancelledError:
                    raise
                except ProviderError as exc:
                    decision = retry_policy.evaluate(exc, retry_index)
                    if not decision.should_retry:
                        last_error = exc
                        break
                    retry_index += 1
                    if decision.delay_seconds > 0.0:
                        await asyncio.sleep(decision.delay_seconds)

            attempt_duration_ms = (time.perf_counter() - attempt_start) * 1000.0
            if last_error is not None or response is None:
                error_type = (
                    type(last_error).__name__ if last_error is not None else "ProviderError"
                )
                error_message = (
                    str(last_error) if last_error is not None else "Unknown provider error"
                )
                attempts.append(
                    AttemptRecord(
                        attempt_number=attempt_number,
                        api_attempts=api_attempts,
                        status="ERROR",
                        response=None,
                        evaluation=None,
                        error_type=error_type,
                        error_message=error_message,
                        duration_ms=attempt_duration_ms,
                    )
                )
                break

            evaluation: EvaluationOutcome = context.evaluator(work_item.test_case, response)
            attempt_status: Literal["PASS", "FAIL"] = "PASS" if evaluation.passed else "FAIL"
            attempts.append(
                AttemptRecord(
                    attempt_number=attempt_number,
                    api_attempts=api_attempts,
                    status=attempt_status,
                    response=response,
                    evaluation=evaluation,
                    error_type=None,
                    error_message=None,
                    duration_ms=attempt_duration_ms,
                )
            )
            if flaky_policy.should_stop_early(attempts):
                break

        final_status = flaky_policy.classify(attempts)
        final_response = next(
            (attempt.response for attempt in reversed(attempts) if attempt.response is not None),
            None,
        )
        total_duration_ms = (time.perf_counter() - item_start) * 1000.0

        return TestExecutionResult(
            test_id=work_item.test_case.id,
            provider_id=provider_id,
            provider=work_item.provider_config.provider,
            model=work_item.provider_config.model,
            status=final_status,
            attempts=tuple(attempts),
            final_response=final_response,
            duration_ms=total_duration_ms,
        )
