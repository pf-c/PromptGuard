"""Anthropic provider adapter implementation."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, ClassVar

import anthropic

from promptguard.config import ProviderName
from promptguard.exceptions import (
    ProviderAuthenticationError,
    ProviderConnectionError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
    parse_retry_after,
)
from promptguard.providers.base import (
    DEFAULT_ANTHROPIC_MAX_TOKENS,
    BaseProviderAdapter,
    FinishReason,
    NormalizedRequest,
    NormalizedResponse,
    TokenUsage,
)

logger = logging.getLogger(__name__)


class AnthropicAdapter(BaseProviderAdapter):
    """Adapter for Anthropic models using AsyncAnthropic."""

    provider_name: ClassVar[ProviderName] = "anthropic"
    default_env_var: ClassVar[str] = "ANTHROPIC_API_KEY"

    def _init_client(self, api_key: str) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(api_key=api_key, max_retries=0)

    def _map_finish_reason(self, reason: str | None) -> FinishReason | None:
        if not reason:
            return None
        match reason:
            case "end_turn" | "stop_sequence":
                return "stop"
            case "max_tokens":
                return "length"
            case "refusal":
                return "content_filter"
            case "tool_use":
                return "tool_calls"
            case _:
                return "other"

    def _translate_error(self, exc: Exception) -> Exception:
        raw_code = getattr(exc, "status_code", None)
        status_code: int | None = raw_code if isinstance(raw_code, int) else None
        request_id: str | None = getattr(exc, "request_id", None)
        retry_after: float | None = None

        response = getattr(exc, "response", None)
        if response is not None and hasattr(response, "headers"):
            retry_after = parse_retry_after(response.headers.get("retry-after"))
            if request_id is None:
                request_id = response.headers.get("request-id")

        if isinstance(exc, anthropic.RateLimitError):
            return ProviderRateLimitError(
                str(exc),
                retry_after=retry_after,
                provider=self.provider_name,
                status_code=status_code or 429,
                request_id=request_id,
            )
        if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
            return ProviderAuthenticationError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.NotFoundError):
            return ProviderModelNotFoundError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code or 404,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.BadRequestError):
            return ProviderInvalidRequestError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code or 400,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.InternalServerError):
            return ProviderServerError(
                str(exc),
                retry_after=retry_after,
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.APITimeoutError):
            return ProviderTimeoutError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code or 408,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.APIConnectionError):
            return ProviderConnectionError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.APIStatusError):
            code = status_code or 500
            if code == 408:
                return ProviderTimeoutError(
                    str(exc),
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code == 429:
                return ProviderRateLimitError(
                    str(exc),
                    retry_after=retry_after,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code in (500, 502, 503, 504, 529) or code >= 500:
                return ProviderServerError(
                    str(exc),
                    retry_after=retry_after,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code in (401, 403):
                return ProviderAuthenticationError(
                    str(exc),
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code == 404:
                return ProviderModelNotFoundError(
                    str(exc),
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            return ProviderInvalidRequestError(
                str(exc),
                provider=self.provider_name,
                status_code=code,
                request_id=request_id,
            )
        if isinstance(exc, anthropic.APIError):
            return ProviderError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        return exc

    async def execute(self, request: NormalizedRequest) -> NormalizedResponse:
        """Execute request against Anthropic Messages API."""
        self.validate_request(request)

        system_parts = [msg.content for msg in request.messages if msg.role == "system"]
        system_prompt = "\n\n".join(system_parts) if system_parts else None

        conversation_messages: list[dict[str, str]] = [
            {"role": msg.role, "content": msg.content}
            for msg in request.messages
            if msg.role != "system"
        ]

        max_tokens = (
            request.parameters.max_tokens
            if request.parameters.max_tokens is not None
            else DEFAULT_ANTHROPIC_MAX_TOKENS
        )

        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": conversation_messages,
            "max_tokens": max_tokens,
        }
        if system_prompt:
            kwargs["system"] = system_prompt

        params = request.parameters
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature
        if params.top_p is not None:
            kwargs["top_p"] = params.top_p

        start_time = time.perf_counter()
        try:
            async with asyncio.timeout(request.timeout):
                raw = await self._client.messages.create(**kwargs)
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                f"Anthropic request timed out after {request.timeout}s",
                provider=self.provider_name,
                status_code=408,
            ) from exc
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            translated = self._translate_error(exc)
            if translated is not exc:
                raise translated from exc
            raise

        latency_ms = (time.perf_counter() - start_time) * 1000.0

        text = "".join(
            block.text for block in raw.content if getattr(block, "type", "") == "text"
        )
        finish_reason = self._map_finish_reason(getattr(raw, "stop_reason", None))

        usage: TokenUsage | None = None
        if raw.usage is not None:
            inp = getattr(raw.usage, "input_tokens", None)
            out = getattr(raw.usage, "output_tokens", None)
            tot = (inp + out) if (inp is not None and out is not None) else None
            usage = TokenUsage(input_tokens=inp, output_tokens=out, total_tokens=tot)

        raw_dict = (
            raw.model_dump()
            if request.include_raw_response and hasattr(raw, "model_dump")
            else None
        )

        return NormalizedResponse(
            text=text,
            provider=self.provider_name,
            model=request.model,
            usage=usage,
            latency_ms=latency_ms,
            request_id=getattr(raw, "id", None),
            finish_reason=finish_reason,
            raw_response=raw_dict,
        )
