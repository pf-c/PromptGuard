"""OpenAI provider adapter implementation."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, ClassVar

import openai

from promptguard.config import ProviderName
from promptguard.exceptions import (
    ProviderAuthenticationError,
    ProviderConnectionError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderModelNotFoundError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderServerError,
    ProviderTimeoutError,
    parse_retry_after,
)
from promptguard.providers.base import (
    BaseProviderAdapter,
    FinishReason,
    NormalizedRequest,
    NormalizedResponse,
    TokenUsage,
)

logger = logging.getLogger(__name__)


class OpenAIAdapter(BaseProviderAdapter):
    """Adapter for OpenAI models using AsyncOpenAI."""

    provider_name: ClassVar[ProviderName] = "openai"
    default_env_var: ClassVar[str] = "OPENAI_API_KEY"

    def _init_client(self, api_key: str) -> openai.AsyncOpenAI:
        return openai.AsyncOpenAI(api_key=api_key, max_retries=0)

    def _map_finish_reason(self, reason: str | None) -> FinishReason | None:
        if not reason:
            return None
        match reason:
            case "stop":
                return "stop"
            case "length":
                return "length"
            case "content_filter":
                return "content_filter"
            case "tool_calls":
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
                request_id = response.headers.get("x-request-id")

        if isinstance(exc, openai.RateLimitError):
            return ProviderRateLimitError(
                str(exc),
                retry_after=retry_after,
                provider=self.provider_name,
                status_code=status_code or 429,
                request_id=request_id,
            )
        if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
            return ProviderAuthenticationError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, openai.NotFoundError):
            return ProviderModelNotFoundError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code or 404,
                request_id=request_id,
            )
        if isinstance(exc, (openai.BadRequestError, openai.UnprocessableEntityError)):
            return ProviderInvalidRequestError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, openai.InternalServerError):
            return ProviderServerError(
                str(exc),
                retry_after=retry_after,
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, openai.APITimeoutError):
            return ProviderTimeoutError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code or 408,
                request_id=request_id,
            )
        if isinstance(exc, openai.APIConnectionError):
            return ProviderConnectionError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        if isinstance(exc, openai.APIStatusError):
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
            if code >= 500:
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
        if isinstance(exc, openai.APIError):
            return ProviderError(
                str(exc),
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )
        return exc

    async def execute(self, request: NormalizedRequest) -> NormalizedResponse:
        """Execute request against OpenAI Chat Completions API."""
        self.validate_request(request)

        messages_payload: list[dict[str, str]] = [
            {"role": msg.role, "content": msg.content} for msg in request.messages
        ]

        kwargs: dict[str, Any] = {
            "model": request.model,
            "messages": messages_payload,
        }

        params = request.parameters
        if params.temperature is not None:
            kwargs["temperature"] = params.temperature
        if params.max_tokens is not None:
            kwargs["max_tokens"] = params.max_tokens
        if params.seed is not None:
            kwargs["seed"] = params.seed
        if params.top_p is not None:
            kwargs["top_p"] = params.top_p

        start_time = time.perf_counter()
        try:
            async with asyncio.timeout(request.timeout):
                raw = await self._client.chat.completions.create(**kwargs)
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                f"OpenAI request timed out after {request.timeout}s",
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

        if not raw.choices:
            raise ProviderResponseError(
                "OpenAI returned a response with no choices",
                provider=self.provider_name,
                request_id=getattr(raw, "id", None),
            )

        choice = raw.choices[0]
        text = choice.message.content or ""
        finish_reason = self._map_finish_reason(getattr(choice, "finish_reason", None))

        usage: TokenUsage | None = None
        if raw.usage is not None:
            usage = TokenUsage(
                input_tokens=raw.usage.prompt_tokens,
                output_tokens=raw.usage.completion_tokens,
                total_tokens=raw.usage.total_tokens,
            )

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
