"""Shared fixtures and HTTP mock transport helpers for end-to-end tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import anthropic
import openai
import pytest
from google import genai
from google.genai import types as genai_types

from promptguard.providers.anthropic import AnthropicAdapter
from promptguard.providers.gemini import GeminiAdapter
from promptguard.providers.openai import OpenAIAdapter

try:
    import httpx as _httpx  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - sandboxed environments with httpx2
    import httpx2 as _httpx  # type: ignore[import-not-found,no-redef]


@dataclass
class RecordedHTTPExchange:
    """Record of an HTTP request dispatched through the mock provider transport."""

    provider: str
    method: str
    url: str


@dataclass
class MockProviderRouter:
    """Routes mocked HTTP requests for OpenAI, Anthropic, and Gemini SDKs."""

    handlers: dict[str, Callable[[Any], Any]] = field(default_factory=dict)
    exchanges: list[RecordedHTTPExchange] = field(default_factory=list)

    def set_handler(self, provider: str, handler: Callable[[Any], Any]) -> None:
        """Register a handler(request) -> httpx.Response for a provider."""
        self.handlers[provider] = handler

    def calls_for(self, provider: str) -> list[RecordedHTTPExchange]:
        """Return all recorded HTTP exchanges for the given provider."""
        return [ex for ex in self.exchanges if ex.provider == provider]

    def _make_transport(self, provider: str) -> Any:
        def _dispatch(request: Any) -> Any:
            self.exchanges.append(
                RecordedHTTPExchange(
                    provider=provider,
                    method=str(request.method),
                    url=str(request.url),
                )
            )
            handler = self.handlers.get(provider)
            if handler is None:
                raise AssertionError(
                    f"Unexpected live HTTP call to unmocked provider '{provider}': "
                    f"{request.method} {request.url}"
                )
            return handler(request)

        return _httpx.MockTransport(_dispatch)


def make_http_response(
    status_code: int,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """Build an httpx.Response with JSON payload and optional headers."""
    return _httpx.Response(status_code, json=json_body, headers=headers or {})


def openai_chat_response(
    text: str,
    *,
    model: str = "gpt-4o-mini",
    prompt_tokens: int = 12,
    completion_tokens: int = 6,
    finish_reason: str = "stop",
    request_id: str = "req-openai-e2e",
) -> Any:
    """Build a valid OpenAI Chat Completions HTTP 200 response."""
    return make_http_response(
        200,
        json_body={
            "id": f"chatcmpl-{request_id}",
            "object": "chat.completion",
            "created": 1700000000,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
        headers={"x-request-id": request_id},
    )


def anthropic_message_response(
    text: str,
    *,
    model: str = "claude-3-5-haiku-latest",
    input_tokens: int = 14,
    output_tokens: int = 7,
    stop_reason: str = "end_turn",
    request_id: str = "req-anthropic-e2e",
) -> Any:
    """Build a valid Anthropic Messages HTTP 200 response."""
    return make_http_response(
        200,
        json_body={
            "id": f"msg_{request_id}",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": text}],
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        },
        headers={"request-id": request_id},
    )


def gemini_generate_response(
    text: str,
    *,
    prompt_tokens: int = 10,
    candidates_tokens: int = 5,
    finish_reason: str = "STOP",
    response_id: str = "resp-gemini-e2e",
) -> Any:
    """Build a valid Gemini generateContent HTTP 200 response."""
    return make_http_response(
        200,
        json_body={
            "candidates": [
                {
                    "content": {"parts": [{"text": text}], "role": "model"},
                    "finishReason": finish_reason,
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt_tokens,
                "candidatesTokenCount": candidates_tokens,
                "totalTokenCount": prompt_tokens + candidates_tokens,
            },
            "responseId": response_id,
        },
    )


@pytest.fixture(autouse=True)
def _isolate_e2e_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate CI variables and provide dummy API keys so no live credentials are needed."""
    for var in (
        "GITHUB_ACTIONS",
        "GITHUB_SHA",
        "GITHUB_REF",
        "GITHUB_REF_NAME",
        "GITHUB_HEAD_REF",
        "GITHUB_SERVER_URL",
        "GITHUB_REPOSITORY",
        "GITHUB_RUN_ID",
        "GITHUB_STEP_SUMMARY",
        "GITLAB_CI",
        "CI_COMMIT_SHA",
        "CI_COMMIT_BRANCH",
        "CI_COMMIT_REF_NAME",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
        "CI_MERGE_REQUEST_IID",
        "CI_JOB_URL",
        "PROMPTGUARD_DB",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GENAI_USE_ENTERPRISE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-dummy-key-1234567890")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-dummy-key-1234567890")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-dummy-key-1234567890")


@pytest.fixture(autouse=True)
def mock_http_providers(monkeypatch: pytest.MonkeyPatch) -> MockProviderRouter:
    """Patch all provider SDK clients to use httpx.MockTransport instead of live HTTP."""
    router = MockProviderRouter()

    def _init_openai(self: OpenAIAdapter, api_key: str) -> openai.AsyncOpenAI:
        return openai.AsyncOpenAI(
            api_key=api_key,
            max_retries=0,
            http_client=_httpx.AsyncClient(transport=router._make_transport("openai")),
        )

    def _init_anthropic(self: AnthropicAdapter, api_key: str) -> anthropic.AsyncAnthropic:
        return anthropic.AsyncAnthropic(
            api_key=api_key,
            max_retries=0,
            http_client=_httpx.AsyncClient(transport=router._make_transport("anthropic")),
        )

    def _init_gemini(self: GeminiAdapter, api_key: str) -> genai.Client:
        return genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(
                httpx_async_client=_httpx.AsyncClient(transport=router._make_transport("gemini"))
            ),
        )

    monkeypatch.setattr(OpenAIAdapter, "_init_client", _init_openai)
    monkeypatch.setattr(AnthropicAdapter, "_init_client", _init_anthropic)
    monkeypatch.setattr(GeminiAdapter, "_init_client", _init_gemini)
    return router
