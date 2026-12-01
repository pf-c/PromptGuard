"""Bounded concurrency control with layered global and per-provider semaphores."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager


class ConcurrencyController:
    """Enforces global and per-provider concurrency limits using asyncio.Semaphore."""

    def __init__(
        self,
        global_limit: int | None = None,
        provider_limits: Mapping[str, int] | None = None,
    ) -> None:
        if global_limit is not None and global_limit < 1:
            raise ValueError(f"global_limit must be >= 1, got {global_limit}")
        for provider_id, limit in (provider_limits or {}).items():
            if limit < 1:
                raise ValueError(
                    f"Concurrency limit for provider {provider_id!r} must be >= 1, got {limit}"
                )

        self._global_semaphore: asyncio.Semaphore | None = (
            asyncio.Semaphore(global_limit) if global_limit is not None else None
        )
        self._provider_semaphores: dict[str, asyncio.Semaphore] = {
            provider_id: asyncio.Semaphore(limit)
            for provider_id, limit in (provider_limits or {}).items()
        }

    @asynccontextmanager
    async def acquire(self, provider_id: str) -> AsyncIterator[None]:
        """Acquire per-provider semaphore (if configured) then global semaphore (if set)."""
        async with AsyncExitStack() as stack:
            provider_sem = self._provider_semaphores.get(provider_id)
            if provider_sem is not None:
                await stack.enter_async_context(provider_sem)
            if self._global_semaphore is not None:
                await stack.enter_async_context(self._global_semaphore)
            yield
