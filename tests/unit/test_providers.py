"""Unit tests for provider adapters, normalization, capabilities, and error handling."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock, MagicMock

import anthropic
import openai
import pytest
from google.genai import errors as gemini_errors

from promptguard.config import GenerationParams, MessageConfig, ProviderConfig
from promptguard.core.models import ResolvedExecutionConfig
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
    ProviderTransientError,
    ProviderUnsupportedCapabilityError,
    parse_retry_after,
    sanitize_error_message,
)
from promptguard.providers import (
    DEFAULT_ANTHROPIC_MAX_TOKENS,
    AnthropicAdapter,
    GeminiAdapter,
    NormalizedMessage,
    NormalizedRequest,
    OpenAIAdapter,
    ProviderRegistry,
    TokenUsage,
    build_normalized_request,
    normalize_prompt,
)

# ---------------------------------------------------------------------------
# AC-1: Prompt and Request Normalization
# ---------------------------------------------------------------------------


def test_normalize_prompt_string() -> None:
    res = normalize_prompt("Hello world")
    assert res == (NormalizedMessage(role="user", content="Hello world"),)


def test_normalize_prompt_message_list() -> None:
    raw = [
        MessageConfig(role="system", content="Be concise"),
        MessageConfig(role="user", content="What is 2+2?"),
        MessageConfig(role="assistant", content="4"),
    ]
    res = normalize_prompt(raw)
    assert len(res) == 3
    assert res[0] == NormalizedMessage(role="system", content="Be concise")
    assert res[1] == NormalizedMessage(role="user", content="What is 2+2?")
    assert res[2] == NormalizedMessage(role="assistant", content="4")


def test_build_normalized_request() -> None:
    config = ResolvedExecutionConfig(
        test_id="test-1",
        provider_id="p-openai",
        provider="openai",
        model="gpt-4o",
        timeout=15.0,
        max_retries=2,
        flaky=MagicMock(),
        parameters=GenerationParams(temperature=0.5, max_tokens=100),
    )
    req = build_normalized_request(config, "Hello prompt", strict_capabilities=True)
    assert req.test_id == "test-1"
    assert req.provider_id == "p-openai"
    assert req.provider == "openai"
    assert req.model == "gpt-4o"
    assert req.timeout == 15.0
    assert req.strict_capabilities is True
    assert req.messages == (NormalizedMessage(role="user", content="Hello prompt"),)
    assert req.parameters.temperature == 0.5


# ---------------------------------------------------------------------------
# AC-4: Error Parsing, Redaction, and Transient/Permanent Taxonomies
# ---------------------------------------------------------------------------


def test_parse_retry_after_seconds() -> None:
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after(" 5.5 ") == 5.5
    assert parse_retry_after("-10") == 0.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("   ") is None
    assert parse_retry_after("invalid") is None
    assert parse_retry_after("inf") is None
    assert parse_retry_after("-inf") is None
    assert parse_retry_after("Infinity") is None
    assert parse_retry_after("nan") is None
    assert parse_retry_after("NaN") is None


def test_parse_retry_after_http_date() -> None:
    future = datetime.now(UTC) + timedelta(seconds=60)
    header_val = format_datetime(future)
    parsed = parse_retry_after(header_val)
    assert parsed is not None
    assert 55.0 <= parsed <= 65.0


def test_sanitize_error_message() -> None:
    raw = "Request failed: Authorization: Bearer sk-1234567890abcdef1234567890"
    cleaned = sanitize_error_message(raw)
    assert "sk-1234567890abcdef1234567890" not in cleaned
    assert "[REDACTED]" in cleaned

    url_msg = (
        "Error accessing "
        "https://generativelanguage.googleapis.com?key=AIzaSyD-1234567890abcdefghij"
    )
    cleaned_url = sanitize_error_message(url_msg)
    assert "AIzaSyD-1234567890abcdefghij" not in cleaned_url
    assert "[REDACTED]" in cleaned_url

    quoted_header_msg = "Headers: {'x-api-key': 'super-secret-value-1234'}"
    cleaned_quoted = sanitize_error_message(quoted_header_msg)
    assert "super-secret-value-1234" not in cleaned_quoted
    assert "{'x-api-key': '[REDACTED]'}" in cleaned_quoted

    json_key_msg = '{"x-goog-api-key": "my-gemini-secret-key", "api_key": "another-secret"}'
    cleaned_json = sanitize_error_message(json_key_msg)
    assert "my-gemini-secret-key" not in cleaned_json
    assert "another-secret" not in cleaned_json
    assert '"x-goog-api-key": "[REDACTED]"' in cleaned_json
    assert '"api_key": "[REDACTED]"' in cleaned_json


def test_base_provider_error_has_is_retryable_false() -> None:
    err = ProviderError("Unknown API error", provider="openai", status_code=418)
    assert err.is_retryable is False
    assert err.status_code == 418


def test_provider_transient_error_is_retryable() -> None:
    err = ProviderRateLimitError("Rate limit", retry_after=3.5, provider="openai", status_code=429)
    assert err.is_retryable is True
    assert err.retry_after == 3.5
    assert err.status_code == 429
    assert isinstance(err, ProviderTransientError)


def test_provider_permanent_error_not_retryable() -> None:
    err = ProviderAuthenticationError("Bad API key", provider="anthropic", status_code=401)
    assert err.is_retryable is False
    assert err.status_code == 401
    assert isinstance(err, ProviderError)


# ---------------------------------------------------------------------------
# AC-5: Upfront Capability Validation
# ---------------------------------------------------------------------------


def test_anthropic_seed_unsupported_strict_mode() -> None:
    cfg = ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest")
    adapter = AnthropicAdapter(cfg, api_key="test-key")
    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(seed=42),
        timeout=10.0,
        strict_capabilities=True,
    )
    with pytest.raises(ProviderUnsupportedCapabilityError) as exc_info:
        adapter.validate_request(req)
    assert "does not support random seed" in str(exc_info.value)


@pytest.mark.asyncio
async def test_anthropic_seed_stripped_non_strict_mode(
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_client = MagicMock()
    mock_response = MagicMock()
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "ok"
    mock_response.content = [text_block]
    mock_response.id = "msg_seed"
    mock_response.stop_reason = "end_turn"
    mock_response.usage = None
    mock_client.messages.create = AsyncMock(return_value=mock_response)

    cfg = ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest")
    adapter = AnthropicAdapter(cfg, client=mock_client)
    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(seed=42),
        timeout=10.0,
        strict_capabilities=False,
    )

    with caplog.at_level("WARNING"):
        res = await adapter.execute(req)

    assert res.text == "ok"
    assert "Stripping unsupported seed parameter" in caplog.text
    kwargs = mock_client.messages.create.await_args.kwargs
    assert "seed" not in kwargs


def test_temperature_out_of_bounds() -> None:
    cfg = ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest")
    adapter = AnthropicAdapter(cfg, api_key="test-key")
    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(temperature=1.5),  # Anthropic max is 1.0
        timeout=10.0,
    )
    with pytest.raises(ProviderInvalidRequestError):
        adapter.validate_request(req)


# ---------------------------------------------------------------------------
# AC-2, AC-3: OpenAI Adapter Execution and Error Translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openai_adapter_success() -> None:
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "Paris is the capital of France."
    mock_choice.finish_reason = "stop"
    mock_response.choices = [mock_choice]
    mock_response.id = "chatcmpl-123"
    mock_response.usage.prompt_tokens = 10
    mock_response.usage.completion_tokens = 7
    mock_response.usage.total_tokens = 17

    mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

    cfg = ProviderConfig(id="p-oai", provider="openai", model="gpt-4o")
    adapter = OpenAIAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-oai",
        provider="openai",
        model="gpt-4o",
        messages=(
            NormalizedMessage(role="system", content="You are a helpful assistant."),
            NormalizedMessage(role="user", content="Capital of France?"),
        ),
        parameters=GenerationParams(temperature=0.2),
        timeout=10.0,
    )

    res = await adapter.execute(req)
    assert res.text == "Paris is the capital of France."
    assert res.provider == "openai"
    assert res.model == "gpt-4o"
    assert res.request_id == "chatcmpl-123"
    assert res.finish_reason == "stop"
    assert res.usage == TokenUsage(input_tokens=10, output_tokens=7, total_tokens=17)
    assert res.latency_ms > 0

    mock_client.chat.completions.create.assert_awaited_once()
    kwargs = mock_client.chat.completions.create.await_args.kwargs
    assert kwargs["messages"] == [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Capital of France?"},
    ]


@pytest.mark.asyncio
async def test_openai_adapter_rate_limit_error() -> None:
    mock_client = MagicMock()
    response = MagicMock()
    response.status_code = 429
    response.headers = {"retry-after": "4"}
    mock_client.chat.completions.create = AsyncMock(
        side_effect=openai.RateLimitError(
            message="Rate limit exceeded",
            response=response,
            body={"error": "rate limit"},
        )
    )

    cfg = ProviderConfig(id="p-oai", provider="openai", model="gpt-4o")
    adapter = OpenAIAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-oai",
        provider="openai",
        model="gpt-4o",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=10.0,
    )

    with pytest.raises(ProviderRateLimitError) as exc_info:
        await adapter.execute(req)

    err = exc_info.value
    assert err.is_retryable is True
    assert err.retry_after == 4.0
    assert err.status_code == 429


@pytest.mark.asyncio
async def test_openai_adapter_timeout_enforcement() -> None:
    mock_client = MagicMock()

    async def slow_call(*args, **kwargs):
        await asyncio.sleep(1.0)

    mock_client.chat.completions.create = AsyncMock(side_effect=slow_call)

    cfg = ProviderConfig(id="p-oai", provider="openai", model="gpt-4o")
    adapter = OpenAIAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-oai",
        provider="openai",
        model="gpt-4o",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=0.05,
    )

    with pytest.raises(ProviderTimeoutError) as exc_info:
        await adapter.execute(req)
    assert exc_info.value.is_retryable is True


@pytest.mark.asyncio
async def test_openai_adapter_cancellation_preservation() -> None:
    mock_client = MagicMock()

    async def cancelled_call(*args, **kwargs):
        raise asyncio.CancelledError()

    mock_client.chat.completions.create = AsyncMock(side_effect=cancelled_call)

    cfg = ProviderConfig(id="p-oai", provider="openai", model="gpt-4o")
    adapter = OpenAIAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-oai",
        provider="openai",
        model="gpt-4o",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=10.0,
    )

    with pytest.raises(asyncio.CancelledError):
        await adapter.execute(req)


# ---------------------------------------------------------------------------
# AC-2, AC-3: Anthropic Adapter Execution and Error Translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_anthropic_adapter_success() -> None:
    mock_client = MagicMock()
    mock_response = MagicMock()
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "Bonjour!"
    mock_response.content = [text_block]
    mock_response.id = "msg_123"
    mock_response.stop_reason = "end_turn"
    mock_response.usage.input_tokens = 15
    mock_response.usage.output_tokens = 5

    mock_client.messages.create = AsyncMock(return_value=mock_response)

    cfg = ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest")
    adapter = AnthropicAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(
            NormalizedMessage(role="system", content="Translate to French"),
            NormalizedMessage(role="user", content="Hello"),
        ),
        parameters=GenerationParams(),
        timeout=10.0,
    )

    res = await adapter.execute(req)
    assert res.text == "Bonjour!"
    assert res.finish_reason == "stop"
    assert res.usage == TokenUsage(input_tokens=15, output_tokens=5, total_tokens=20)
    assert res.request_id == "msg_123"

    mock_client.messages.create.assert_awaited_once()
    kwargs = mock_client.messages.create.await_args.kwargs
    assert kwargs["system"] == "Translate to French"
    assert kwargs["messages"] == [{"role": "user", "content": "Hello"}]
    assert kwargs["max_tokens"] == DEFAULT_ANTHROPIC_MAX_TOKENS


@pytest.mark.asyncio
async def test_anthropic_adapter_overloaded_529_transient_error() -> None:
    mock_client = MagicMock()
    response = MagicMock()
    response.status_code = 529
    response.headers = {}
    mock_client.messages.create = AsyncMock(
        side_effect=anthropic.InternalServerError(
            message="Overloaded",
            response=response,
            body={"error": "overloaded"},
        )
    )

    cfg = ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest")
    adapter = AnthropicAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=10.0,
    )

    with pytest.raises(ProviderServerError) as exc_info:
        await adapter.execute(req)
    assert exc_info.value.is_retryable is True


# ---------------------------------------------------------------------------
# AC-2, AC-3: Gemini Adapter Execution and Error Translation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gemini_adapter_success() -> None:
    mock_client = MagicMock()
    mock_aio = MagicMock()
    mock_models = MagicMock()
    mock_client.aio = mock_aio
    mock_aio.models = mock_models

    mock_response = MagicMock()
    candidate = MagicMock()
    part = MagicMock()
    part.text = "Gemini response text"
    part.thought = False
    candidate.content.parts = [part]
    candidate.finish_reason = "STOP"
    mock_response.candidates = [candidate]
    mock_response.response_id = "gemini-resp-1"
    mock_response.usage_metadata.prompt_token_count = 8
    mock_response.usage_metadata.candidates_token_count = 12
    mock_response.usage_metadata.total_token_count = 20

    mock_models.generate_content = AsyncMock(return_value=mock_response)

    cfg = ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash")
    adapter = GeminiAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-gem",
        provider="gemini",
        model="gemini-2.0-flash",
        messages=(
            NormalizedMessage(role="system", content="System instruction"),
            NormalizedMessage(role="user", content="Tell me a joke"),
            NormalizedMessage(role="assistant", content="Knock knock"),
            NormalizedMessage(role="user", content="Who's there?"),
        ),
        parameters=GenerationParams(temperature=0.7),
        timeout=10.0,
    )

    res = await adapter.execute(req)
    assert res.text == "Gemini response text"
    assert res.finish_reason == "stop"
    assert res.usage == TokenUsage(input_tokens=8, output_tokens=12, total_tokens=20)
    assert res.request_id == "gemini-resp-1"

    mock_models.generate_content.assert_awaited_once()
    kwargs = mock_models.generate_content.await_args.kwargs
    assert kwargs["model"] == "gemini-2.0-flash"
    assert len(kwargs["contents"]) == 3
    assert kwargs["contents"][0].role == "user"
    assert kwargs["contents"][1].role == "model"
    assert kwargs["contents"][2].role == "user"


@pytest.mark.asyncio
async def test_gemini_adapter_resource_exhausted_error() -> None:
    mock_client = MagicMock()
    mock_aio = MagicMock()
    mock_models = MagicMock()
    mock_client.aio = mock_aio
    mock_aio.models = mock_models

    mock_models.generate_content = AsyncMock(
        side_effect=gemini_errors.APIError(429, "Resource has been exhausted (e.g. check quota).")
    )

    cfg = ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash")
    adapter = GeminiAdapter(cfg, client=mock_client)

    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-gem",
        provider="gemini",
        model="gemini-2.0-flash",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=10.0,
    )

    with pytest.raises(ProviderRateLimitError) as exc_info:
        await adapter.execute(req)
    assert exc_info.value.is_retryable is True


# ---------------------------------------------------------------------------
# AC-6: Provider Registry
# ---------------------------------------------------------------------------


def test_registry_missing_api_key_raises_auth_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    registry = ProviderRegistry()
    cfg = ProviderConfig(id="p1", provider="openai", model="gpt-4o")

    with pytest.raises(ProviderAuthenticationError) as exc_info:
        registry.get_adapter(cfg)
    assert "Missing API key" in str(exc_info.value)


def test_registry_custom_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_CUSTOM_OPENAI_KEY", "custom-secret-key")
    registry = ProviderRegistry()
    cfg = ProviderConfig(
        id="p1",
        provider="openai",
        model="gpt-4o",
        api_key_env="MY_CUSTOM_OPENAI_KEY",
    )
    adapter = registry.get_adapter(cfg)
    assert isinstance(adapter, OpenAIAdapter)
    assert adapter.config.id == "p1"


def test_registry_client_injection() -> None:
    registry = ProviderRegistry()
    mock_client = MagicMock()
    cfg = ProviderConfig(id="p1", provider="anthropic", model="claude-3-5-sonnet-latest")

    adapter = registry.get_adapter(cfg, client=mock_client)
    assert isinstance(adapter, AnthropicAdapter)
    assert adapter._client is mock_client


@pytest.mark.asyncio
async def test_registry_aclose_cleanup() -> None:
    registry = ProviderRegistry()
    mock_client1 = MagicMock()
    mock_client1.close = AsyncMock()
    mock_client2 = MagicMock()
    mock_client2.close = AsyncMock(side_effect=RuntimeError("close failed"))
    mock_client3 = MagicMock()
    mock_client3.close = AsyncMock()

    cfg1 = ProviderConfig(id="p1", provider="openai", model="gpt-4o")
    cfg2 = ProviderConfig(id="p2", provider="openai", model="gpt-4o-mini")
    cfg3 = ProviderConfig(id="p3", provider="anthropic", model="claude-3-5-sonnet-latest")

    registry.get_adapter(cfg1, client=mock_client1)
    registry.get_adapter(cfg2, client=mock_client2)
    registry.get_adapter(cfg3, client=mock_client3)

    await registry.aclose()
    mock_client1.close.assert_awaited_once()
    mock_client2.close.assert_awaited_once()
    mock_client3.close.assert_awaited_once()
    assert len(registry._managed_adapters) == 0
    assert len(registry._cached_adapters) == 0


@pytest.mark.asyncio
async def test_registry_caching_by_id_and_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "env-key-1")
    registry = ProviderRegistry()
    cfg = ProviderConfig(id="p1", provider="openai", model="gpt-4o")

    a_env_1 = registry.get_adapter(cfg)
    a_env_2 = registry.get_adapter(cfg)
    assert a_env_1 is a_env_2

    a_key_1 = registry.get_adapter(cfg, api_key="explicit-key-1")
    a_key_2 = registry.get_adapter(cfg, api_key="explicit-key-1")
    a_key_diff = registry.get_adapter(cfg, api_key="explicit-key-2")
    assert a_key_1 is a_key_2
    assert a_key_1 is not a_env_1
    assert a_key_1 is not a_key_diff

    await registry.aclose()
    assert len(registry._cached_adapters) == 0
    assert len(registry._managed_adapters) == 0


def test_registry_unknown_provider_raises() -> None:
    registry = ProviderRegistry()
    cfg = ProviderConfig.model_construct(
        id="p-unknown",
        provider="unknown",
        model="m1",
    )
    with pytest.raises(ProviderInvalidRequestError):
        registry.get_adapter(cfg)


# ---------------------------------------------------------------------------
# Additional Coverage: Error Translation, Timeouts, Cancellation, Edge Cases
# ---------------------------------------------------------------------------


def _make_req(provider: str, model: str, *, include_raw: bool = False) -> NormalizedRequest:
    return NormalizedRequest(
        test_id="t1",
        provider_id=f"p-{provider}",
        provider=provider,  # type: ignore[arg-type]
        model=model,
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=10.0,
        include_raw_response=include_raw,
    )


def _mock_http_response(status_code: int, headers: dict[str, str] | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    return resp


def test_openai_error_translation_branches() -> None:
    adapter = OpenAIAdapter(
        ProviderConfig(id="p-oai", provider="openai", model="gpt-4o"),
        client=MagicMock(),
    )
    req_obj = MagicMock()

    cases: list[tuple[Exception, type[ProviderError], bool]] = [
        (
            openai.AuthenticationError("bad key", response=_mock_http_response(401), body=None),
            ProviderAuthenticationError,
            False,
        ),
        (
            openai.PermissionDeniedError("forbidden", response=_mock_http_response(403), body=None),
            ProviderAuthenticationError,
            False,
        ),
        (
            openai.NotFoundError("no model", response=_mock_http_response(404), body=None),
            ProviderModelNotFoundError,
            False,
        ),
        (
            openai.BadRequestError("bad req", response=_mock_http_response(400), body=None),
            ProviderInvalidRequestError,
            False,
        ),
        (
            openai.UnprocessableEntityError("unproc", response=_mock_http_response(422), body=None),
            ProviderInvalidRequestError,
            False,
        ),
        (
            openai.InternalServerError("server", response=_mock_http_response(500), body=None),
            ProviderServerError,
            True,
        ),
        (openai.APITimeoutError(request=req_obj), ProviderTimeoutError, True),
        (openai.APIConnectionError(message="conn", request=req_obj), ProviderConnectionError, True),
        (
            openai.APIStatusError("timeout", response=_mock_http_response(408), body=None),
            ProviderTimeoutError,
            True,
        ),
        (
            openai.APIStatusError(
                "rate",
                response=_mock_http_response(429, {"retry-after": "2"}),
                body=None,
            ),
            ProviderRateLimitError,
            True,
        ),
        (
            openai.APIStatusError("bad gw", response=_mock_http_response(502), body=None),
            ProviderServerError,
            True,
        ),
        (
            openai.APIStatusError("teapot", response=_mock_http_response(418), body=None),
            ProviderInvalidRequestError,
            False,
        ),
        (openai.APIError("generic", request=req_obj, body=None), ProviderError, False),
    ]

    for raw_exc, expected_cls, expected_retryable in cases:
        translated = adapter._translate_error(raw_exc)
        assert isinstance(translated, expected_cls), f"Failed for {raw_exc!r}: got {translated!r}"
        assert translated.is_retryable is expected_retryable


def test_anthropic_error_translation_branches() -> None:
    adapter = AnthropicAdapter(
        ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest"),
        client=MagicMock(),
    )
    req_obj = MagicMock()

    cases: list[tuple[Exception, type[ProviderError], bool]] = [
        (
            anthropic.RateLimitError(
                "rate",
                response=_mock_http_response(429, {"retry-after": "3", "request-id": "req_1"}),
                body=None,
            ),
            ProviderRateLimitError,
            True,
        ),
        (
            anthropic.AuthenticationError("bad key", response=_mock_http_response(401), body=None),
            ProviderAuthenticationError,
            False,
        ),
        (
            anthropic.PermissionDeniedError(
                "forbidden", response=_mock_http_response(403), body=None
            ),
            ProviderAuthenticationError,
            False,
        ),
        (
            anthropic.NotFoundError("no model", response=_mock_http_response(404), body=None),
            ProviderModelNotFoundError,
            False,
        ),
        (
            anthropic.BadRequestError("bad req", response=_mock_http_response(400), body=None),
            ProviderInvalidRequestError,
            False,
        ),
        (anthropic.APITimeoutError(request=req_obj), ProviderTimeoutError, True),
        (
            anthropic.APIConnectionError(message="conn", request=req_obj),
            ProviderConnectionError,
            True,
        ),
        (
            anthropic.APIStatusError("timeout", response=_mock_http_response(408), body=None),
            ProviderTimeoutError,
            True,
        ),
        (
            anthropic.APIStatusError("rate", response=_mock_http_response(429), body=None),
            ProviderRateLimitError,
            True,
        ),
        (
            anthropic.APIStatusError("overloaded", response=_mock_http_response(529), body=None),
            ProviderServerError,
            True,
        ),
        (
            anthropic.APIStatusError("teapot", response=_mock_http_response(418), body=None),
            ProviderInvalidRequestError,
            False,
        ),
        (anthropic.APIError("generic", request=req_obj, body=None), ProviderError, False),
    ]

    for raw_exc, expected_cls, expected_retryable in cases:
        translated = adapter._translate_error(raw_exc)
        assert isinstance(translated, expected_cls), f"Failed for {raw_exc!r}: got {translated!r}"
        assert translated.is_retryable is expected_retryable


def test_gemini_error_translation_branches() -> None:
    adapter = GeminiAdapter(
        ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash"),
        client=MagicMock(),
    )

    cases: list[tuple[Exception, type[ProviderError], bool]] = [
        (gemini_errors.APIError(408, "Request timeout"), ProviderTimeoutError, True),
        (gemini_errors.APIError(429, "Too many requests"), ProviderRateLimitError, True),
        (gemini_errors.APIError(401, "Unauthenticated"), ProviderAuthenticationError, False),
        (gemini_errors.APIError(403, "Permission denied"), ProviderAuthenticationError, False),
        (gemini_errors.APIError(404, "Not found"), ProviderModelNotFoundError, False),
        (gemini_errors.APIError(400, "Invalid argument"), ProviderInvalidRequestError, False),
        (gemini_errors.APIError(422, "Unprocessable"), ProviderInvalidRequestError, False),
        (gemini_errors.APIError(503, "Service unavailable"), ProviderServerError, True),
        # Status code must take precedence over substring matches
        (
            gemini_errors.APIError(400, "Model NOT_FOUND or RESOURCE_EXHAUSTED"),
            ProviderInvalidRequestError,
            False,
        ),
        (
            gemini_errors.APIError(500, "NOT_FOUND in backend"),
            ProviderServerError,
            True,
        ),
        (gemini_errors.APIError(418, "Teapot"), ProviderError, False),
        (RuntimeError("DNS resolution failed"), ProviderConnectionError, True),
    ]

    for raw_exc, expected_cls, expected_retryable in cases:
        translated = adapter._translate_error(raw_exc)
        assert isinstance(translated, expected_cls), f"Failed for {raw_exc!r}: got {translated!r}"
        assert translated.is_retryable is expected_retryable


def test_gemini_httpx_timeout_and_transport_translation() -> None:
    try:
        import httpx  # type: ignore[import-not-found]
    except ImportError:
        import httpx2 as httpx  # type: ignore[no-redef]

    adapter = GeminiAdapter(
        ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash"),
        client=MagicMock(),
    )

    timeout_exc = httpx.ReadTimeout("read timed out")
    translated_timeout = adapter._translate_error(timeout_exc)
    assert isinstance(translated_timeout, ProviderTimeoutError)
    assert translated_timeout.is_retryable is True
    assert translated_timeout.status_code == 408

    transport_exc = httpx.ConnectError("connection reset")
    translated_conn = adapter._translate_error(transport_exc)
    assert isinstance(translated_conn, ProviderConnectionError)
    assert translated_conn.is_retryable is True


@pytest.mark.asyncio
async def test_anthropic_timeout_and_cancellation() -> None:
    mock_client = MagicMock()

    async def slow_call(*args, **kwargs):
        await asyncio.sleep(1.0)

    mock_client.messages.create = AsyncMock(side_effect=slow_call)
    adapter = AnthropicAdapter(
        ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest"),
        client=mock_client,
    )
    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-ant",
        provider="anthropic",
        model="claude-3-5-sonnet-latest",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=0.05,
    )
    with pytest.raises(ProviderTimeoutError) as exc_info:
        await adapter.execute(req)
    assert exc_info.value.is_retryable is True

    mock_client.messages.create = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await adapter.execute(_make_req("anthropic", "claude-3-5-sonnet-latest"))


@pytest.mark.asyncio
async def test_gemini_timeout_cancellation_and_aclose() -> None:
    mock_client = MagicMock()
    mock_aio = MagicMock()
    mock_models = MagicMock()
    mock_client.aio = mock_aio
    mock_aio.models = mock_models
    mock_aio.aclose = AsyncMock()
    mock_client.close = MagicMock()

    async def slow_call(*args, **kwargs):
        await asyncio.sleep(1.0)

    mock_models.generate_content = AsyncMock(side_effect=slow_call)
    adapter = GeminiAdapter(
        ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash"),
        client=mock_client,
    )
    req = NormalizedRequest(
        test_id="t1",
        provider_id="p-gem",
        provider="gemini",
        model="gemini-2.0-flash",
        messages=(NormalizedMessage(role="user", content="hi"),),
        parameters=GenerationParams(),
        timeout=0.05,
    )
    with pytest.raises(ProviderTimeoutError) as exc_info:
        await adapter.execute(req)
    assert exc_info.value.is_retryable is True

    mock_models.generate_content = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await adapter.execute(_make_req("gemini", "gemini-2.0-flash"))

    await adapter.aclose()
    mock_aio.aclose.assert_awaited_once()
    mock_client.close.assert_called_once()


@pytest.mark.asyncio
async def test_response_edge_cases() -> None:
    # OpenAI: empty choices raises ProviderResponseError
    oai_client = MagicMock()
    oai_resp = MagicMock()
    oai_resp.choices = []
    oai_resp.id = "cmpl-empty"
    oai_client.chat.completions.create = AsyncMock(return_value=oai_resp)
    oai_adapter = OpenAIAdapter(
        ProviderConfig(id="p-oai", provider="openai", model="gpt-4o"),
        client=oai_client,
    )
    with pytest.raises(ProviderResponseError):
        await oai_adapter.execute(_make_req("openai", "gpt-4o"))

    # OpenAI: include_raw_response, usage=None, unknown finish_reason -> "other"
    oai_choice = MagicMock()
    oai_choice.message.content = None
    oai_choice.finish_reason = "custom_reason"
    oai_resp.choices = [oai_choice]
    oai_resp.usage = None
    oai_resp.model_dump = MagicMock(return_value={"id": "cmpl-empty"})
    res_oai = await oai_adapter.execute(_make_req("openai", "gpt-4o", include_raw=True))
    assert res_oai.text == ""
    assert res_oai.usage is None
    assert res_oai.finish_reason == "other"
    assert res_oai.raw_response == {"id": "cmpl-empty"}

    # Anthropic: non-text blocks skipped, refusal finish_reason, include_raw_response
    ant_client = MagicMock()
    thinking_block = MagicMock()
    thinking_block.type = "thinking"
    thinking_block.text = "internal thought"
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "final answer"
    ant_resp = MagicMock()
    ant_resp.content = [thinking_block, text_block]
    ant_resp.stop_reason = "refusal"
    ant_resp.usage = None
    ant_resp.id = "msg-1"
    ant_resp.model_dump = MagicMock(return_value={"id": "msg-1"})
    ant_client.messages.create = AsyncMock(return_value=ant_resp)
    ant_adapter = AnthropicAdapter(
        ProviderConfig(id="p-ant", provider="anthropic", model="claude-3-5-sonnet-latest"),
        client=ant_client,
    )
    res_ant = await ant_adapter.execute(
        _make_req("anthropic", "claude-3-5-sonnet-latest", include_raw=True)
    )
    assert res_ant.text == "final answer"
    assert res_ant.finish_reason == "content_filter"
    assert res_ant.usage is None
    assert res_ant.raw_response == {"id": "msg-1"}

    # Gemini: empty candidates raises ProviderResponseError
    gem_client = MagicMock()
    gem_resp = MagicMock()
    gem_resp.candidates = []
    gem_resp.response_id = "gem-empty"
    gem_client.aio.models.generate_content = AsyncMock(return_value=gem_resp)
    gem_adapter = GeminiAdapter(
        ProviderConfig(id="p-gem", provider="gemini", model="gemini-2.0-flash"),
        client=gem_client,
    )
    with pytest.raises(ProviderResponseError):
        await gem_adapter.execute(_make_req("gemini", "gemini-2.0-flash"))

    # Gemini: thought parts excluded, total_token_count computed when None
    thought_part = MagicMock()
    thought_part.text = "hidden thought"
    thought_part.thought = True
    ans_part = MagicMock()
    ans_part.text = "visible answer"
    ans_part.thought = False
    cand = MagicMock()
    cand.content.parts = [thought_part, ans_part]
    cand.finish_reason = "SAFETY"
    gem_resp.candidates = [cand]
    gem_resp.usage_metadata.prompt_token_count = 11
    gem_resp.usage_metadata.candidates_token_count = 9
    gem_resp.usage_metadata.total_token_count = None
    gem_resp.model_dump = MagicMock(return_value={"response_id": "gem-empty"})
    res_gem = await gem_adapter.execute(_make_req("gemini", "gemini-2.0-flash", include_raw=True))
    assert res_gem.text == "visible answer"
    assert res_gem.finish_reason == "content_filter"
    assert res_gem.usage == TokenUsage(input_tokens=11, output_tokens=9, total_tokens=20)
    assert res_gem.raw_response == {"response_id": "gem-empty"}
