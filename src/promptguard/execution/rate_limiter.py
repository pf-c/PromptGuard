"""Independent per-provider rate limiting backed by aiolimiter."""

from __future__ import annotations

from collections.abc import Mapping

from aiolimiter import AsyncLimiter

from promptguard.config import RateLimitConfig


class ProviderRateLimiter:
    """Holds independent AsyncLimiter instances per configured provider_id."""

    def __init__(self, provider_limits: Mapping[str, RateLimitConfig] | None = None) -> None:
        self._limiters: dict[str, AsyncLimiter] = {
            provider_id: AsyncLimiter(
                max_rate=cfg.max_rate,
                time_period=cfg.time_period,
            )
            for provider_id, cfg in (provider_limits or {}).items()
        }

    def has_limiter(self, provider_id: str) -> bool:
        """Return whether a rate limiter is configured for the given provider_id."""
        return provider_id in self._limiters

    async def acquire(self, provider_id: str) -> None:
        """Acquire rate capacity for provider_id, or return immediately if unconfigured."""
        limiter = self._limiters.get(provider_id)
        if limiter is not None:
            await limiter.acquire()
