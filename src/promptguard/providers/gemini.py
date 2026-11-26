"""Google Gemini provider adapter implementation."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, ClassVar

from google import genai
from google.genai import errors, types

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


class GeminiAdapter(BaseProviderAdapter):
    """Adapter for Google Gemini models using the google-genai SDK."""

    provider_name: ClassVar[ProviderName] = "gemini"
    default_env_var: ClassVar[str] = "GEMINI_API_KEY"

    def _init_client(self, api_key: str) -> genai.Client:
        return genai.Client(api_key=api_key)

    def _map_finish_reason(self, reason: Any) -> FinishReason | None:
        if not reason:
            return None
        reason_str = str(reason).upper()
        if "STOP" in reason_str:
            return "stop"
        if "MAX_TOKENS" in reason_str or "LENGTH" in reason_str:
            return "length"
        if any(term in reason_str for term in ("SAFETY", "BLOCKLIST", "PROHIBITED", "SPII")):
            return "content_filter"
        if "TOOL" in reason_str:
            return "tool_calls"
        return "other"

    def _translate_error(self, exc: Exception) -> Exception:
        raw_code = getattr(exc, "code", None)
        status_code: int | None = raw_code if isinstance(raw_code, int) else None
        request_id: str | None = getattr(exc, "response_id", None)
        retry_after: float | None = None

        response = getattr(exc, "response", None)
        if response is not None and hasattr(response, "headers"):
            retry_after = parse_retry_after(response.headers.get("retry-after"))

        err_str = str(exc)

        if isinstance(exc, errors.APIError):
            code = status_code or 500
            if code in (408, 429) or "RESOURCE_EXHAUSTED" in err_str:
                return ProviderRateLimitError(
                    err_str,
                    retry_after=retry_after,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code in (401, 403) or any(
                s in err_str for s in ("UNAUTHENTICATED", "PERMISSION_DENIED")
            ):
                return ProviderAuthenticationError(
                    err_str,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code == 404 or "NOT_FOUND" in err_str:
                return ProviderModelNotFoundError(
                    err_str,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code in (400, 422) or "INVALID_ARGUMENT" in err_str:
                return ProviderInvalidRequestError(
                    err_str,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            if code >= 500 or any(s in err_str for s in ("INTERNAL", "UNAVAILABLE")):
                return ProviderServerError(
                    err_str,
                    retry_after=retry_after,
                    provider=self.provider_name,
                    status_code=code,
                    request_id=request_id,
                )
            return ProviderError(
                err_str,
                provider=self.provider_name,
                status_code=code,
                request_id=request_id,
            )

        if "connect" in err_str.lower() or "dns" in err_str.lower():
            return ProviderConnectionError(
                err_str,
                provider=self.provider_name,
                status_code=status_code,
                request_id=request_id,
            )

        return exc

    async def execute(self, request: NormalizedRequest) -> NormalizedResponse:
        """Execute request against Google Gemini generate_content API."""
        self.validate_request(request)

        system_parts = [msg.content for msg in request.messages if msg.role == "system"]
        system_instruction = "\n\n".join(system_parts) if system_parts else None

        contents: list[types.Content] = []
        for msg in request.messages:
            if msg.role == "system":
                continue
            role = "model" if msg.role == "assistant" else "user"
            part = types.Part.from_text(text=msg.content)
            contents.append(types.Content(role=role, parts=[part]))

        config_kwargs: dict[str, Any] = {}
        if system_instruction:
            config_kwargs["system_instruction"] = system_instruction

        params = request.parameters
        if params.temperature is not None:
            config_kwargs["temperature"] = params.temperature
        if params.max_tokens is not None:
            config_kwargs["max_output_tokens"] = params.max_tokens
        if params.seed is not None:
            config_kwargs["seed"] = params.seed
        if params.top_p is not None:
            config_kwargs["top_p"] = params.top_p

        config = types.GenerateContentConfig(**config_kwargs) if config_kwargs else None

        start_time = time.perf_counter()
        try:
            async with asyncio.timeout(request.timeout):
                aio_client = getattr(self._client, "aio", self._client)
                models_client = getattr(aio_client, "models", aio_client)
                raw = await models_client.generate_content(
                    model=request.model,
                    contents=contents,
                    config=config,
                )
        except TimeoutError as exc:
            raise ProviderTimeoutError(
                f"Gemini request timed out after {request.timeout}s",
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

        candidates = getattr(raw, "candidates", None)
        if not candidates:
            raise ProviderResponseError(
                "Gemini returned a response with no candidates",
                provider=self.provider_name,
                request_id=getattr(raw, "response_id", None),
            )

        candidate = candidates[0]
        text = ""
        if candidate.content and candidate.content.parts:
            text = "".join(
                p.text
                for p in candidate.content.parts
                if getattr(p, "text", None) and not getattr(p, "thought", False)
            )

        finish_reason = self._map_finish_reason(getattr(candidate, "finish_reason", None))

        usage: TokenUsage | None = None
        usage_meta = getattr(raw, "usage_metadata", None)
        if usage_meta is not None:
            inp = getattr(usage_meta, "prompt_token_count", None)
            out = getattr(usage_meta, "candidates_token_count", None)
            tot = getattr(usage_meta, "total_token_count", None)
            if tot is None and inp is not None and out is not None:
                tot = inp + out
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
            request_id=getattr(raw, "response_id", None),
            finish_reason=finish_reason,
            raw_response=raw_dict,
        )
