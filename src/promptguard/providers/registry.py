"""Provider adapter registry for resolving and caching adapter instances."""

from __future__ import annotations

import logging
from typing import Any

from promptguard.config import ProviderConfig, ProviderName
from promptguard.exceptions import ProviderInvalidRequestError
from promptguard.providers.anthropic import AnthropicAdapter
from promptguard.providers.base import BaseProviderAdapter
from promptguard.providers.gemini import GeminiAdapter
from promptguard.providers.openai import OpenAIAdapter

logger = logging.getLogger(__name__)


class ProviderRegistry:
    """Registry managing adapter classes and cached adapter instances per execution run."""

    def __init__(self) -> None:
        self._registry: dict[str, type[BaseProviderAdapter]] = {
            "openai": OpenAIAdapter,
            "anthropic": AnthropicAdapter,
            "gemini": GeminiAdapter,
        }
        self._cached_adapters: dict[tuple[str, str | None], BaseProviderAdapter] = {}
        self._managed_adapters: list[BaseProviderAdapter] = []

    def register(self, name: ProviderName | str, adapter_cls: type[BaseProviderAdapter]) -> None:
        """Register a custom adapter class for a provider name."""
        self._registry[name] = adapter_cls

    def get_adapter(
        self,
        config: ProviderConfig,
        *,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> BaseProviderAdapter:
        """Retrieve cached adapter or instantiate new adapter for a ProviderConfig."""
        cache_key = (config.id, api_key)
        if client is None and cache_key in self._cached_adapters:
            return self._cached_adapters[cache_key]

        adapter_cls = self._registry.get(config.provider)
        if adapter_cls is None:
            raise ProviderInvalidRequestError(
                f"No adapter registered for provider {config.provider!r}",
                provider=config.provider,
            )

        adapter = adapter_cls(config, api_key=api_key, client=client)
        self._managed_adapters.append(adapter)
        if client is None:
            self._cached_adapters[cache_key] = adapter
        return adapter

    async def aclose(self) -> None:
        """Close all managed adapter client sessions cleanly."""
        for adapter in self._managed_adapters:
            try:
                await adapter.aclose()
            except Exception as exc:
                logger.warning(
                    "Error closing adapter for provider %r: %s",
                    adapter.provider_name,
                    exc,
                )
        self._managed_adapters.clear()
        self._cached_adapters.clear()
