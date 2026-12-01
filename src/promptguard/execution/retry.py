"""Transient API retry policy with exponential backoff and full jitter."""

from __future__ import annotations

import random
from dataclasses import dataclass

from promptguard.exceptions import ProviderError, ProviderTransientError


@dataclass(frozen=True, slots=True)
class RetryDecision:
    """Outcome of evaluating whether a failed API call should be retried."""

    should_retry: bool
    delay_seconds: float
    reason: str


class RetryPolicy:
    """Determines retry eligibility and backoff delay for provider errors."""

    def __init__(
        self,
        max_retries: int,
        base_delay: float = 1.0,
        max_retry_delay: float = 60.0,
        rng: random.Random | None = None,
    ) -> None:
        if max_retries < 0:
            raise ValueError(f"max_retries must be >= 0, got {max_retries}")
        if base_delay < 0.0:
            raise ValueError(f"base_delay must be >= 0.0, got {base_delay}")
        if max_retry_delay < 0.0:
            raise ValueError(f"max_retry_delay must be >= 0.0, got {max_retry_delay}")

        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_retry_delay = max_retry_delay
        self._rng = rng if rng is not None else random.Random()

    def evaluate(self, error: ProviderError, retry_index: int) -> RetryDecision:
        """Evaluate whether to retry after a failed adapter call.

        Args:
            error: The normalized ProviderError raised by the adapter.
            retry_index: 0-based retry index (0 after the initial attempt fails).
        """
        if not isinstance(error, ProviderTransientError) or not error.is_retryable:
            return RetryDecision(
                should_retry=False,
                delay_seconds=0.0,
                reason="permanent_error",
            )

        if retry_index >= self.max_retries:
            return RetryDecision(
                should_retry=False,
                delay_seconds=0.0,
                reason="max_retries_exhausted",
            )

        if error.retry_after is not None:
            if error.retry_after > self.max_retry_delay:
                return RetryDecision(
                    should_retry=False,
                    delay_seconds=0.0,
                    reason="retry_after_exceeds_max_delay",
                )
            return RetryDecision(
                should_retry=True,
                delay_seconds=max(0.0, error.retry_after),
                reason="retry_after_honored",
            )

        cap = min(self.max_retry_delay, self.base_delay * (2**retry_index))
        delay = self._rng.uniform(0.0, cap)
        return RetryDecision(
            should_retry=True,
            delay_seconds=delay,
            reason="exponential_backoff_jitter",
        )
