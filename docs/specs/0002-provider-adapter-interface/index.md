# 0002. Provider Adapter Interface and Normalized Execution Models

**Date**: 2026-11-26
**Status**: Accepted

## Summary

This specification defines the provider adapter interface, normalized request and response models, and error translation layer for PromptGuard. PromptGuard executes test cases across multiple language model vendors while keeping execution deterministic and isolated from external vendor libraries. This design introduces normalized message formats, provider capabilities, explicit exception classifications, and concrete adapters for OpenAI, Anthropic, and Google Gemini.

## Requirements

**User stories**:
- As a test runner, I want a single normalized request and response structure across all model providers so that test execution and assertion evaluation remain vendor agnostic.
- As an execution scheduler, I want provider errors clearly classified as transient or permanent so that API retries occur only when failures can succeed on retry.
- As a test author, I want prompt configurations to normalize transparently into conversation messages so that single string prompts and multi turn dialogue run consistently.
- As an operator, I want vendor specific client libraries completely isolated inside their respective adapters so that dependencies do not pollute core testing logic.

**Acceptance criteria**:
- **AC-1**: Prompt normalization converts single string prompts and message lists into a unified tuple of normalized messages with system, user, and assistant roles.
- **AC-2**: The base provider adapter interface mandates an asynchronous execute method returning a normalized response containing text, token usage, latency, finish reason, and request identifiers.
- **AC-3**: Dedicated adapter implementations for OpenAI, Anthropic, and Gemini encapsulate vendor client calls with internal vendor retries disabled and without exposing vendor types to callers.
- **AC-4**: Vendor exceptions translate deterministically into PromptGuard exceptions, with transient errors (including HTTP 408, 429, 500, 502, 503, 504, and Anthropic 529) exposing an is retryable flag set to true and parsed retry after seconds.
- **AC-5**: Provider capabilities enforce validation upfront, rejecting out of bounds parameters and rejecting unsupported features such as random seed on Anthropic when strict capability mode is enabled.
- **AC-6**: A provider registry resolves and instantiates provider adapters based on provider configuration, supporting custom environment variable names for credentials, async connection cleanup, and client injection for unit tests.

## Decision

**Chosen option**: Option 1: Official Provider Client Libraries Isolated Inside Adapter Classes

PromptGuard will use official vendor client libraries (openai, anthropic, google-genai) inside isolated adapter classes, translating inputs and outputs through immutable normalized models.

**Implementation skills**: python-best-practices (.agents/skills/python-best-practices/), python-async-best-practices (.agents/skills/python-async-best-practices/)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:

```python
type FinishReason = Literal["stop", "length", "content_filter", "tool_calls", "other"]

DEFAULT_ANTHROPIC_MAX_TOKENS: Final[int] = 4096

@dataclass(frozen=True, slots=True)
class NormalizedMessage:
    role: Literal["system", "user", "assistant"]
    content: str

@dataclass(frozen=True, slots=True)
class NormalizedRequest:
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
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None

@dataclass(frozen=True, slots=True)
class NormalizedResponse:
    text: str
    provider: ProviderName
    model: str
    usage: TokenUsage | None
    latency_ms: float
    request_id: str | None
    finish_reason: FinishReason | None
    raw_response: dict[str, Any] | None = None
```

**Exception taxonomy**:

```python
class ProviderError(PromptGuardError):
    def __init__(
        self,
        message: str,
        *,
        provider: ProviderName | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None: ...

class ProviderTransientError(ProviderError):
    is_retryable: bool = True
    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        provider: ProviderName | None = None,
        status_code: int | None = None,
        request_id: str | None = None,
    ) -> None: ...

class ProviderRateLimitError(ProviderTransientError): ...
class ProviderServerError(ProviderTransientError): ...
class ProviderTimeoutError(ProviderTransientError): ...
class ProviderConnectionError(ProviderTransientError): ...

class ProviderPermanentError(ProviderError):
    is_retryable: bool = False

class ProviderAuthenticationError(ProviderPermanentError): ...
class ProviderInvalidRequestError(ProviderPermanentError): ...
class ProviderModelNotFoundError(ProviderPermanentError): ...
class ProviderUnsupportedCapabilityError(ProviderPermanentError): ...
class ProviderResponseError(ProviderPermanentError): ...
```

**API surface**:

| Function or Method | Parameters | Return Type | Role and Key Errors |
|---|---|---|---|
| `normalize_prompt` | `prompt: str \| list[MessageConfig]` | `tuple[NormalizedMessage, ...]` | Normalizes string or message list into message tuples |
| `build_normalized_request` | `config: ResolvedExecutionConfig, prompt: str \| list[MessageConfig], strict_capabilities: bool = False` | `NormalizedRequest` | Combines resolved configuration and messages into an immutable request |
| `BaseProviderAdapter.__init__` | `config: ProviderConfig, *, api_key: str \| None = None, client: Any \| None = None` | `None` | Initializes client; reads environment variable; accepts injected client for tests |
| `BaseProviderAdapter.execute` | `request: NormalizedRequest` | `NormalizedResponse` | Asynchronously dispatches call, translates output, catches vendor errors |
| `BaseProviderAdapter.validate_request` | `request: NormalizedRequest` | `None` | Validates capability bounds; raises `ProviderUnsupportedCapabilityError` |
| `BaseProviderAdapter.aclose` | `None` | `None` | Closes underlying asynchronous client connection pools cleanly |
| `ProviderRegistry.__init__` | `None` | `None` | Instantiable registry instance scoped per run to prevent global state |
| `ProviderRegistry.get_adapter` | `config: ProviderConfig` | `BaseProviderAdapter` | Instantiates or retrieves cached adapter instance for provider config |
| `ProviderRegistry.register` | `name: ProviderName, adapter_cls: type[BaseProviderAdapter]` | `None` | Registers an adapter class for a provider name |
| `ProviderRegistry.aclose` | `None` | `None` | Closes all managed adapter client sessions |

**Value sourcing**:

| Action | Value produced or displayed | Source |
|---|---|---|
| Request normalization | `messages` tuple | String prompt converts to single user message; message list preserves exact role and content |
| Request normalization | `parameters` | Merged generation parameters from `ResolvedExecutionConfig.parameters` |
| Request normalization | `timeout` | Timeout float from `ResolvedExecutionConfig.timeout` |
| OpenAI execution | `text` | Extracted from `response.choices[0].message.content or ""` (raises `ProviderResponseError` if choices list is empty) |
| Anthropic execution | `text` | Concatenated non empty text blocks: `"".join(b.text for b in response.content if getattr(b, "type", "") == "text")` |
| Gemini execution | `text` | Concatenated text parts from first candidate, excluding thought parts: `"".join(p.text for p in candidate.content.parts if getattr(p, "text", None) and not getattr(p, "thought", False))` |
| Token usage | `usage` | OpenAI: direct prompt and completion tokens. Anthropic: input tokens and output tokens; total tokens computed as sum. Gemini: prompt token count and candidates token count; total token count used verbatim or computed |
| Latency measurement | `latency_ms` | Measured strictly around the external vendor await using `time.perf_counter()` elapsed milliseconds |
| Request identifier | `request_id` | OpenAI: `response.id`. Anthropic: `response.id`. Gemini: `getattr(response, "response_id", None)` |
| Finish reason mapping | `finish_reason` | Normalized to closed set: `stop` (OpenAI stop, Anthropic end_turn/stop_sequence, Gemini STOP), `length` (OpenAI length, Anthropic max_tokens, Gemini MAX_TOKENS), `content_filter` (OpenAI content_filter, Anthropic refusal, Gemini SAFETY/BLOCKLIST), `tool_calls` (OpenAI tool_calls, Anthropic tool_use), `other` for other non empty strings, or `None` |
| Error translation | `is_retryable` | `True` for HTTP status codes in `{408, 429}` or `>= 500` (including Anthropic 529), connection drops, and timeouts. `False` for 400, 401, 403, 404, 422 |
| Retry header parsing | `retry_after` | Float seconds parsed from `Retry-After` header supporting both integer seconds and RFC 9110 HTTP date format; clamped to zero if negative; `None` if absent or malformed |
| Credential redaction | sanitized message | Regex scrubbing function stripping raw keys, `?key=...` query parameters, and authentication header values before exception creation |

**Multi turn message translation rules**:
- Anthropic: All `NormalizedMessage` instances with `role == "system"` are joined with double newlines and passed to the top level `system` parameter. The `messages` payload contains alternating `user` and `assistant` messages only.
- Gemini: All `NormalizedMessage` instances with `role == "system"` are joined with double newlines and passed to `types.GenerateContentConfig(system_instruction=...)`. For conversation turns, `NormalizedMessage` with `role == "assistant"` maps to `role = "model"`.
- OpenAI: System messages remain inline as `{"role": "system", "content": ...}` in the messages list.

**Key invariants**:
- The core framework and assertion engine must never import vendor SDK packages or handle vendor specific response objects.
- Normalized requests and responses are immutable frozen dataclasses.
- Vendor clients must be initialized with internal retries disabled (`max_retries = 0`) so PromptGuard execution scheduling retains full control over retries.
- Every external vendor call must be guarded by `async with asyncio.timeout(request.timeout):`, mapping any timeout into `ProviderTimeoutError`.
- `asyncio.CancelledError` must never be caught, wrapped, or suppressed; it must re raise immediately to allow clean cancellation.
- Unsupported provider capabilities (such as requesting a seed on Anthropic) trigger a `ProviderUnsupportedCapabilityError` when `request.strict_capabilities` is `True`; when `False`, unsupported parameters are stripped with a warning.
- Credentials must be read strictly from environment variables specified by `ProviderConfig.api_key_env` (or default vendor environment keys), never hardcoded or stored in test files.
- Error messages must redact sensitive credential strings before raising exceptions.
- Phase 2 execution is strictly non streaming. Streaming responses are out of scope.
- Adapters and registries must implement `aclose()` to close underlying client connection pools cleanly.

**Security model**:
- Credentials originate exclusively from system environment variables.
- When an API key environment variable is missing, adapters fail fast during instantiation with `ProviderAuthenticationError`.
- Error logs and exception strings must not format raw authentication headers.

**Configuration required**:
- `OPENAI_API_KEY`: default environment variable for OpenAI authentication.
- `ANTHROPIC_API_KEY`: default environment variable for Anthropic authentication.
- `GEMINI_API_KEY`: default environment variable for Google Gemini authentication.

**Critical test scenarios**:
- Happy path execution: mock async vendor response returns a complete `NormalizedResponse` with populated text, token usage, latency, and request id (verifies **AC-2**, **AC-3**).
- Rate limit error translation: HTTP 429 rate limit maps to `ProviderRateLimitError` with `is_retryable = True` and parsed retry after seconds (verifies **AC-4**).
- Server error translation: HTTP 503 service unavailable and Anthropic 529 overloaded map to `ProviderServerError` with `is_retryable = True` (verifies **AC-4**).
- Authentication error translation: HTTP 401 unauthorized maps to `ProviderAuthenticationError` with `is_retryable = False` (verifies **AC-4**).
- Request timeout enforcement: delayed mock trigger causes `asyncio.timeout` to fire, mapping to `ProviderTimeoutError` with `is_retryable = True` (verifies **AC-4**).
- Cancellation preservation: cancelling an in flight adapter call re raises `asyncio.CancelledError` cleanly without wrapping in `ProviderError` (verifies **AC-2**).
- Unsupported capability guard: requesting seed on Anthropic adapter raises `ProviderUnsupportedCapabilityError` when strict mode is active, and strips seed with a warning when non strict (verifies **AC-5**).
- Prompt normalization: string prompt converts to a single user message; mixed system, user, and assistant list preserves exact order and contents (verifies **AC-1**).
- Registry resolution: `ProviderConfig` with provider `openai` yields an `OpenAIAdapter` configured with custom key environment name (verifies **AC-6**).
- Resource cleanup: calling `aclose()` on registry closes all underlying adapter clients without resource leaks (verifies **AC-6**).

## Build plan

0. Add dependencies `openai`, `anthropic`, and `google-genai` to `dependencies`, and `pytest-asyncio` to dev dependencies in `pyproject.toml` (verifies **AC-3**).
1. Define normalized request and response dataclasses (`NormalizedMessage`, `NormalizedRequest`, `TokenUsage`, `NormalizedResponse`, `FinishReason`) in `src/promptguard/providers/base.py` (verifies **AC-1**, **AC-2**).
2. Implement prompt normalization helpers converting string or message lists into normalized message tuples in `src/promptguard/providers/base.py` (verifies **AC-1**).
3. Extend the exception hierarchy in `src/promptguard/exceptions.py` with `ProviderTransientError`, `ProviderPermanentError`, specialized subclasses, and `Retry-After` parsing (verifies **AC-4**).
4. Define `BaseProviderAdapter` abstract base class with capability validation, async `execute`, client injection hook, and async `aclose` in `src/promptguard/providers/base.py` (verifies **AC-2**, **AC-5**, **AC-6**).
5. Implement `OpenAIAdapter` in `src/promptguard/providers/openai.py` using `AsyncOpenAI(max_retries=0)` with error mapping and parameter conversion (verifies **AC-2**, **AC-3**, **AC-4**).
6. Implement `AnthropicAdapter` in `src/promptguard/providers/anthropic.py` using `AsyncAnthropic(max_retries=0)` with message conversion, `DEFAULT_ANTHROPIC_MAX_TOKENS`, error mapping, and seed policy (verifies **AC-2**, **AC-3**, **AC-4**, **AC-5**).
7. Implement `GeminiAdapter` in `src/promptguard/providers/gemini.py` using `google-genai` async client with error mapping and parameter conversion (verifies **AC-2**, **AC-3**, **AC-4**, **AC-5**).
8. Implement `ProviderRegistry` in `src/promptguard/providers/registry.py` providing instantiable registry, adapter caching, and async `aclose` (verifies **AC-6**).
9. Add unit tests for prompt normalization, capability validation, adapter error translation, timeout enforcement, cancellation, and registry dispatch in `tests/unit/test_providers.py` (verifies **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**).

## Consequences

### Positive
- Execution engine and assertion runners interact exclusively with normalized data structures.
- Clear separation between retryable transient network errors and non retryable configuration errors simplifies the Phase 3 scheduler.
- Upfront capability checks eliminate wasted network calls and ambiguous provider error messages.
- New providers can be added simply by implementing `BaseProviderAdapter` and registering with `ProviderRegistry`.
- Disabling SDK internal retries guarantees PromptGuard retains full determinism over retry attempts.

### Negative
- Requires maintaining client library dependencies for OpenAI, Anthropic, and Google Gemini.
- Adapters must translate disparate parameter conventions (for example, Anthropic accepts max tokens as a required parameter, while OpenAI treats it as optional).

## Follow-up

- Phase 3: Wire the async runner, concurrency scheduler, and rate limiter to dispatch normalized requests through these adapters.
- Maintain optional dependency extras in `pyproject.toml` if users wish to install PromptGuard with subsets of vendor providers.
