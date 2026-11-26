"""Base provider adapter interface, normalized data models, and prompt helpers."""

from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar, Final, Literal

from promptguard.config import GenerationParams, MessageConfig, ProviderConfig, ProviderName
from promptguard.core.models import PROVIDER_CAPABILITIES, ResolvedExecutionConfig
from promptguard.exceptions import (
    ProviderAuthenticationError,
    ProviderInvalidRequestError,
    ProviderUnsupportedCapabilityError,
)

logger = logging.getLogger(__name__)

type FinishReason = Literal["stop", "length", "content_filter", "tool_calls", "other"]

DEFAULT_ANTHROPIC_MAX_TOKENS: Final[int] = 4096


@dataclass(frozen=True, slots=True)
class NormalizedMessage:
    """Normalized chat message with a standard role."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class NormalizedRequest:
    """Immutable normalized request dispatched to provider adapters."""

    test_id: str
    provider_id: str
    provider: ProviderName
    model: str
    messages: tuple[NormalizedMessage, ...]
    parameters: GenerationParams
    timeout: float
    strict_capabilities: bool = False
    include_raw_response: bool = False


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Normalized token counts."""

    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None


@dataclass(frozen=True, slots=True)
class NormalizedResponse:
    """Immutable normalized response returned by provider adapters."""

    text: str
    provider: ProviderName
    model: str
    usage: TokenUsage | None
    latency_ms: float
    request_id: str | None
    finish_reason: FinishReason | None
    raw_response: dict[str, Any] | None = None


def normalize_prompt(prompt: str | list[MessageConfig]) -> tuple[NormalizedMessage, ...]:
    """Convert a string or list of MessageConfig into a normalized tuple of messages."""
    if isinstance(prompt, str):
        return (NormalizedMessage(role="user", content=prompt),)
    return tuple(NormalizedMessage(role=m.role, content=m.content) for m in prompt)


def build_normalized_request(
    config: ResolvedExecutionConfig,
    prompt: str | list[MessageConfig],
    strict_capabilities: bool = False,
    include_raw_response: bool = False,
) -> NormalizedRequest:
    """Build an immutable NormalizedRequest from a resolved execution config and prompt."""
    messages = normalize_prompt(prompt)
    return NormalizedRequest(
        test_id=config.test_id,
        provider_id=config.provider_id,
        provider=config.provider,
        model=config.model,
        messages=messages,
        parameters=config.parameters,
        timeout=config.timeout,
        strict_capabilities=strict_capabilities,
        include_raw_response=include_raw_response,
    )


class BaseProviderAdapter(ABC):
    """Abstract base class for all LLM provider adapters."""

    provider_name: ClassVar[ProviderName]
    default_env_var: ClassVar[str]

    def __init__(
        self,
        config: ProviderConfig,
        *,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> None:
        self.config = config
        self._injected_client = client is not None
        if client is not None:
            self._client = client
        else:
            env_var = config.api_key_env or self.default_env_var
            resolved_key = api_key or os.environ.get(env_var)
            if not resolved_key:
                raise ProviderAuthenticationError(
                    f"Missing API key for provider {config.id!r}. "
                    f"Set environment variable {env_var!r} or pass api_key.",
                    provider=self.provider_name,
                )
            self._client = self._init_client(resolved_key)

    @abstractmethod
    def _init_client(self, api_key: str) -> Any:
        """Instantiate the vendor-specific asynchronous client with internal retries disabled."""

    def validate_request(self, request: NormalizedRequest) -> None:
        """Validate request against provider capabilities, raising on unsupported features."""
        caps = PROVIDER_CAPABILITIES.get(self.provider_name)
        if caps is None:
            return

        params = request.parameters
        if params.temperature is not None and (
            params.temperature < caps.min_temperature
            or params.temperature > caps.max_temperature
        ):
            raise ProviderInvalidRequestError(
                f"Temperature {params.temperature} is out of bounds for {self.provider_name} "
                f"(min: {caps.min_temperature}, max: {caps.max_temperature})",
                provider=self.provider_name,
            )

        if params.seed is not None and not caps.supports_seed:
            if request.strict_capabilities:
                raise ProviderUnsupportedCapabilityError(
                    f"Provider {self.provider_name!r} does not support random seed.",
                    provider=self.provider_name,
                )
            logger.warning(
                "Stripping unsupported seed parameter for provider %r (strict_capabilities=False)",
                self.provider_name,
            )

    @abstractmethod
    async def execute(self, request: NormalizedRequest) -> NormalizedResponse:
        """Asynchronously dispatch call to vendor API, returning a NormalizedResponse."""

    async def aclose(self) -> None:
        """Close client sessions and connection pools cleanly."""
        if hasattr(self._client, "close"):
            res = self._client.close()
            if hasattr(res, "__await__"):
                await res
        elif hasattr(self._client, "aclose"):
            res = self._client.aclose()
            if hasattr(res, "__await__"):
                await res
