# Review, feat/provider-adapters, 2026-11-27

**Reviewed by**: pro (author model not specified)
**Scope**: 11 files, branch `feat/provider-adapters` vs `main` (`29d6d7c085efbbbf73d3d1062f3753af65a51a91`)
**Verdict**: Blocked

## Summary
This change implements Phase 2's provider adapter layer: immutable normalized request/response models, prompt normalization, an expanded `ProviderError` hierarchy with credential redaction and `Retry-After` parsing, concrete `OpenAIAdapter`, `AnthropicAdapter`, and `GeminiAdapter` implementations, `ProviderRegistry`, and 22 unit tests. The overall architecture cleanly isolates vendor SDKs behind `BaseProviderAdapter` and keeps `asyncio.CancelledError` unswallowed and `asyncio.timeout` enforced on every call. However, `GeminiAdapter` leaks its async HTTP client pool on `aclose()` and allows raw `httpx2` transport/timeout exceptions to escape untranslated, alongside HTTP `408` error misclassification, a missing `is_retryable` attribute on `ProviderError`, redaction/parsing edge gaps in `exceptions.py`, and major test coverage gaps across error branches and non-strict capability stripping.

## Blockers

### 🔴 Gemini adapter leaks async HTTP client session on `aclose()`, `src/promptguard/providers/gemini.py:37`
**Problem**: `GeminiAdapter` inherits `BaseProviderAdapter.aclose()` (`src/promptguard/providers/base.py:164-173`), which checks `if hasattr(self._client, "close"):` and then `elif hasattr(self._client, "aclose"):`. Because `google.genai.Client` defines a synchronous `.close()` method that only closes the sync `httpx2.Client` (and explicitly documents that async resources require `await client.aio.aclose()`), `GeminiAdapter.aclose()` skips `self._client.aio.aclose()` completely. Inspecting the installed `google-genai` client confirms `_api_client._async_resources_are_closed()` stays `False` after `client.close()`.
**Why it matters**: Every execution run using `GeminiAdapter` and `ProviderRegistry.aclose()` leaks an open async `httpx2` (or `aiohttp`) connection pool, violating Spec 0002 AC-6 and `AGENTS.md` resource cleanup requirements and causing `BaseApiClient.__del__` to schedule orphaned `aclose()` tasks on GC.
**Suggested fix**: Override `aclose()` on `GeminiAdapter` to await `self._client.aio.aclose()` (when `aio.aclose` exists) in addition to calling `self._client.close()`, and test real/mock `.aio.aclose()` cleanup through `ProviderRegistry.aclose()`.

### 🔴 Gemini adapter leaks raw `httpx2` timeout and connection exceptions untranslated, `src/promptguard/providers/gemini.py:60`
**Problem**: `google-genai` uses `httpx2` (installed in this project without `httpx`) and does not wrap transport errors like `httpx2.TimeoutException` (`ConnectTimeout`, `ReadTimeout`, `WriteTimeout`, `PoolTimeout`) or `httpx2.ConnectError` / `httpx2.NetworkError` / `httpx2.RemoteProtocolError` into `google.genai.errors.APIError`. `httpx2.TimeoutException` does not inherit from built-in `TimeoutError`, and `GeminiAdapter._translate_error` (`src/promptguard/providers/gemini.py:120`) only falls back to `if "connect" in err_str.lower() or "dns" in err_str.lower():`, which misses `httpx2.TimeoutException`, `ConnectError("[Errno 11001] getaddrinfo failed")`, `RemoteProtocolError`, and `OSError`.
**Why it matters**: Network timeouts and connection drops from Gemini escape `execute()` as raw `httpx2` exceptions instead of `ProviderTimeoutError` / `ProviderConnectionError` (`is_retryable=True`). This leaks transport library types to the core framework (`AGENTS.md` §2) and causes Phase 3 retry scheduling to treat transient network failures as unhandled framework crashes (exit code 4). Also, inside `errors.APIError` handling (`src/promptguard/providers/gemini.py:74-105`), raw substring checks (`"RESOURCE_EXHAUSTED" in err_str`, `"NOT_FOUND" in err_str`, etc.) are evaluated alongside status codes and can misclassify a 400 error whose message contains one of those tokens; prefer checking HTTP `code` first and inspecting structured `exc.status`.
**Suggested fix**: Explicitly translate `httpx2.TimeoutException` (and `httpx.TimeoutException` / `asyncio.TimeoutError` if present) to `ProviderTimeoutError`, and `httpx2.TransportError` / `OSError` (and `aiohttp.ClientError` if importable) to `ProviderConnectionError`, and prioritize numeric HTTP `status_code` / structured `exc.status` over arbitrary message substring matching.

## Major

### 🟠 HTTP `408` Request Timeout misclassified as `ProviderRateLimitError`, `src/promptguard/providers/openai.py:125`
**Problem**: All three adapters (`src/promptguard/providers/openai.py:125`, `src/promptguard/providers/anthropic.py:125`, `src/promptguard/providers/gemini.py:74`) map HTTP status code `408` to `ProviderRateLimitError` instead of `ProviderTimeoutError`. Notably, in the Anthropic SDK, `anthropic.RequestTimeoutError` (`408`) subclasses `APIStatusError` rather than `APITimeoutError`, so Anthropic 408 responses hit that `APIStatusError` branch and become `ProviderRateLimitError`, contradicting each adapter's own `status_code=408` assignment on `ProviderTimeoutError`.
**Why it matters**: Even though both are `ProviderTransientError`, misclassifying server timeouts as rate limits corrupts error reporting, rate-limit diagnostics, and any Phase 3 per-provider rate-limit backoff triggered specifically on `ProviderRateLimitError`.
**Suggested fix**: Map `code == 408` to `ProviderTimeoutError` and keep `code == 429` mapped to `ProviderRateLimitError` in all three adapters.

### 🟠 Base `ProviderError` lacks `is_retryable` attribute despite being instantiated directly, `src/promptguard/exceptions.py:88`
**Problem**: `ProviderTransientError` defines `is_retryable = True` and `ProviderPermanentError` defines `is_retryable = False`, but `ProviderError` does not define `is_retryable` at all. All three adapters (`src/promptguard/providers/openai.py:162`, `src/promptguard/providers/anthropic.py:162`, `src/promptguard/providers/gemini.py:113`) return `ProviderError(...)` directly in their fallback `APIError` branches.
**Why it matters**: Any caller (such as Phase 3 retry logic) catching `ProviderError` and inspecting `exc.is_retryable` will crash with `AttributeError` when a fallback `ProviderError` is raised.
**Suggested fix**: Define `is_retryable: bool = False` on `ProviderError` (and retain `is_retryable: bool = True` on `ProviderTransientError`).

### 🟠 Quoted API keys leak past `sanitize_error_message`, and `parse_retry_after` accepts `inf`/`nan`, `src/promptguard/exceptions.py:16`
**Problem**: `_RE_AUTH_HEADER` (`r"(?i)(api[_-]?key[\s:=]+)[A-Za-z0-9_\-\.]{8,}"`) does not match quoted header or JSON values like `{'x-api-key': 'custom-secret-1234'}` or `"x-goog-api-key": "my_secret_key"` because quotes sit between `:` and the secret. Separately, `parse_retry_after` (`src/promptguard/exceptions.py:43-47`) calls `float(val_str)` without `math.isfinite(val)`, so `"inf"` returns `float("inf")` and `"nan"` returns `0.0` (since Python's `max(0.0, float("nan"))` evaluates to `0.0`) instead of `None`.
**Why it matters**: Non-`sk-`/`AIza`-prefixed credentials in serialized HTTP header dicts can leak into error messages/logs (`AGENTS.md` §11), and a malformed `Retry-After: inf` header would cause Phase 3 retry sleeps to hang forever.
**Suggested fix**: Allow optional whitespace and matching single/double quotes after `:` / `=` in `_RE_AUTH_HEADER` (and similarly protect `authorization` headers), and return `None` in `parse_retry_after` when `not math.isfinite(val)`.

### 🟠 `ProviderRegistry` skips caching and `aclose()` tracking when `api_key` or `client` is passed, `src/promptguard/providers/registry.py:41`
**Problem**: `ProviderRegistry.get_adapter` (`src/promptguard/providers/registry.py:42, 53`) bypasses `_cached_adapters` whenever `api_key` or `client` is non-`None`, and `register()` does not invalidate stale cached adapters. Because `aclose()` only iterates `_cached_adapters`, any adapter created with an explicit `api_key` or injected `client` is never closed by `registry.aclose()`. Moreover, `test_registry_aclose_cleanup` (`tests/unit/test_providers.py:538-541`) discards the return value of its first `get_adapter` call and manually writes into the private `registry._cached_adapters["p1"]` dict to make `aclose()` do something.
**Why it matters**: Production or integration callers passing per-provider `api_key` overrides leak unclosed async clients, and the unit test bypasses the registry's real lifecycle management rather than verifying it.
**Suggested fix**: Track all registry-instantiated adapters for `aclose()` (or cache consistently by a key covering config identity and override parameters, invalidating on `register()`), and rewrite `test_registry_aclose_cleanup` to test `get_adapter` + `aclose()` through the public API without mutating `_cached_adapters`.

### 🟠 Major unit test coverage gaps across error translation, capability stripping, and adapter branches, `tests/unit/test_providers.py:1`
**Problem**: Under `TESTS = configured`, significant branching, error handling, and security-relevant behavior in the new code lacks test coverage:
- Non-strict capability stripping (`AnthropicAdapter` with `seed` and `strict_capabilities=False` logging a warning and omitting `seed` from the request payload — explicitly required by Spec 0002 Critical Test Scenarios AC-5).
- Permanent and transient error branches across all three adapters (`AuthenticationError`/`401`/`403`, `PermissionDeniedError`, `NotFoundError`/`404`, `BadRequestError`/`400`/`422`, `InternalServerError`/`5xx`, `APITimeoutError`, `APIConnectionError`, `APIStatusError` fallback, and Gemini `401`/`403`/`404`/`400`/`5xx`/transport errors).
- Timeout and `CancelledError` preservation on `AnthropicAdapter` and `GeminiAdapter` (only tested on `OpenAIAdapter`).
- Response normalization edge cases: empty `choices` (`OpenAIAdapter` `ProviderResponseError`), empty `candidates` (`GeminiAdapter` `ProviderResponseError`), Gemini `thought=True` filtering, Gemini `total_token_count=None` sum fallback, Gemini `config.system_instruction` verification (currently unasserted in `test_gemini_adapter_success`), `include_raw_response=True`, and non-`text` blocks in `AnthropicAdapter`.
- `ProviderRegistry` caching reuse, `register()`, unknown provider error, `aclose()` error resilience, `ProviderError` automatic message sanitization, `_RE_AUTH_HEADER` redaction, and verifying `max_retries=0` in `_init_client`.
**Why it matters**: Regressions in error classification, retryability flags, client cleanup, or credential sanitization will go undetected by the test suite.
**Suggested fix**: Add focused unit tests covering each adapter's error translations, timeout/cancellation paths, non-strict `seed` stripping with log assertion, response edge cases, registry public lifecycle, and end-to-end `ProviderError` redaction.

## Minor

### 🟡 `AnthropicAdapter.execute` crashes on `raw.content is None` and omits empty-content check, `src/promptguard/providers/anthropic.py:223`
**Problem**: Unlike `OpenAIAdapter` (`if not raw.choices:`) and `GeminiAdapter` (`if not candidates:`), `AnthropicAdapter.execute` iterates `raw.content` directly (`for block in raw.content`) and reads `block.text` without guarding `None`.
**Why it matters**: If a response or mock has `raw.content = None` (or a text block with `text = None`), `execute()` raises `TypeError` (treated as an internal framework crash, exit code 4) rather than `ProviderResponseError` (exit code 3).
**Suggested fix**: Guard `raw.content` against `None` (raising `ProviderResponseError` when `raw.content is None` or empty where no content blocks exist) and coerce `getattr(block, "text", None) or ""`.

### 🟡 Dead `_injected_client` attribute and falsy `api_key=""` fallback in `BaseProviderAdapter.__init__`, `src/promptguard/providers/base.py:114`
**Problem**: `self._injected_client = client is not None` (`src/promptguard/providers/base.py:114`) is never read anywhere. On line 119, `resolved_key = api_key or os.environ.get(env_var)` treats an explicitly passed empty string `api_key=""` as absent and silently falls back to the environment variable, and does not strip whitespace-only keys.
**Why it matters**: Passing `api_key=""` in tests or callers while an env var is set silently authenticates with the env var instead of failing fast with `ProviderAuthenticationError`.
**Suggested fix**: Remove unused `_injected_client` (or use it explicitly if intended) and resolve `api_key` with `api_key if api_key is not None else os.environ.get(env_var)`, checking `.strip()`.

### 🟡 `BaseProviderAdapter.validate_request` ignores `supports_top_p`, `supports_max_tokens`, `timeout`, and empty `messages`, `src/promptguard/providers/base.py:132`
**Problem**: `ProviderCapabilities` (`src/promptguard/core/models.py:37-38`) defines `supports_top_p` and `supports_max_tokens`, and `NormalizedRequest` carries `provider`, `timeout`, and `messages`, but `validate_request` only checks `temperature` and `seed`. Also, `AnthropicAdapter` and `GeminiAdapter` do not reject requests that contain only `system` messages before dispatching empty conversation arrays to the API.
**Why it matters**: Direct callers constructing `NormalizedRequest` with `timeout <= 0`, mismatched `provider`, empty `messages`, or custom provider capabilities with `supports_top_p=False` fail late instead of failing upfront.
**Suggested fix**: Validate `request.provider == self.provider_name`, `request.timeout > 0`, non-empty `messages` (and non-empty conversation turns where required), and `supports_top_p` / `supports_max_tokens` against `PROVIDER_CAPABILITIES`.

### 🟡 `GeminiAdapter._init_client` relies on default `http_options` and `_map_finish_reason` mis-maps tool errors, `src/promptguard/providers/gemini.py:43`
**Problem**: `genai.Client(api_key=api_key)` leaves `http_options.retry_options` as `None`. Inspection of `google/genai/_api_client.py:2289` shows that while `tenacity` uses 1 attempt, `google-genai` still runs an implicit `asyncio.sleep(1 + randint(0, 9))` retry on connection errors if `aiohttp` is present in the environment unless `retry_options` is set. Separately, `_map_finish_reason` (`src/promptguard/providers/gemini.py:56-57`) checks `if "TOOL" in reason_str:`, mapping `UNEXPECTED_TOOL_CALL` and `TOO_MANY_TOOL_CALLS` to `"tool_calls"` instead of `"other"`, and omits `RECITATION` / `MODEL_ARMOR` from `"content_filter"`.
**Why it matters**: Installing `aiohttp` in the runtime environment re-enables hidden SDK connection retries inside Gemini calls, and error finish reasons are reported as normal tool calls.
**Suggested fix**: Pass `http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1))` in `GeminiAdapter._init_client`, and match exact/known `FinishReason` names instead of `"TOOL" in reason_str`.

### 🟡 Duplicated async timeout, cancellation, error-translation, and raw-dump flow across all three adapters, `src/promptguard/providers/openai.py:193`
**Problem**: `OpenAIAdapter.execute`, `AnthropicAdapter.execute`, and `GeminiAdapter.execute` duplicate the exact same `perf_counter()` timing, `async with asyncio.timeout(request.timeout):`, `TimeoutError` -> `ProviderTimeoutError`, `CancelledError` re-raise, `_translate_error` dispatch, and `raw.model_dump()` handling.
**Why it matters**: Triplicated async error/timing plumbing makes fixes (like timeout/transport handling) easy to miss in one adapter while fixing another.
**Suggested fix**: Extract a shared helper coroutine on `BaseProviderAdapter` (e.g. `_dispatch_with_timeout`) that wraps timing, timeout, cancellation, and `_translate_error` hook invocation.

### 🟡 OpenAI and Anthropic client timeouts default to SDK `600s` (and `5s` connect) instead of `request.timeout`, `src/promptguard/providers/openai.py:42`
**Problem**: `AsyncOpenAI(api_key=api_key, max_retries=0)` and `AsyncAnthropic(api_key=api_key, max_retries=0)` keep the SDK's default `Timeout(connect=5.0, read=600.0, write=600.0, pool=600.0)` while `execute()` only enforces `asyncio.timeout(request.timeout)` around the call.
**Why it matters**: Requests configured with `timeout > 600.0` (or slow TLS/TCP handshakes >5s when `request.timeout=15.0`) are cut off by the SDK's internal `httpx2` timeout before `request.timeout` elapses.
**Suggested fix**: Pass `timeout=request.timeout` to the SDK request call (or disable SDK read timeout in `_init_client` so `asyncio.timeout(request.timeout)` is the sole timeout boundary).

### 🟡 `BaseProviderAdapter.aclose` uses `if/elif` and `__await__` attribute check, `src/promptguard/providers/base.py:164`
**Problem**: `aclose()` uses `if hasattr(self._client, "close"): ... elif hasattr(self._client, "aclose"): ...` and `hasattr(res, "__await__")` instead of `inspect.isawaitable(res)`.
**Why it matters**: Clients exposing both sync `.close()` and async `.aclose()` never have `.aclose()` awaited, and `inspect.isawaitable` handles coroutine/generator/awaitable objects uniformly.
**Suggested fix**: Prefer `aclose` (or call both when non-redundant) and check `inspect.isawaitable(res)`.

## Nits
- ⚪ `src/promptguard/exceptions.py:55`, catch `(TypeError, ValueError, IndexError, OverflowError)` around `parsedate_to_datetime` instead of broad `Exception`.
- ⚪ `src/promptguard/exceptions.py:95`, drop the redundant `Literal["openai", "anthropic", "gemini"]` union from `ProviderError` and `ProviderTransientError` since `ProviderName` already defines it.
- ⚪ `src/promptguard/providers/anthropic.py:133`, `code in (500, 502, 503, 504, 529)` is redundant before `or code >= 500`.
- ⚪ `src/promptguard/providers/openai.py:220`, guard `choice.message is None` defensively before reading `choice.message.content`.
- ⚪ `tests/unit/test_providers.py:73`, use `FlakyConfig()` instead of `MagicMock()` in `test_build_normalized_request`, assert `latency_ms >= 0` on line 221 to avoid clock-tie flakes, and avoid asserting on private `adapter._client` on line 528.

## Strengths
- Clean domain isolation: vendor SDK imports (`openai`, `anthropic`, `google.genai`) stay strictly inside their respective adapter modules, exposing only frozen `NormalizedRequest`, `NormalizedResponse`, `NormalizedMessage`, and `TokenUsage` dataclasses to callers.
- `asyncio.CancelledError` is explicitly re-raised before generic exception translation in every adapter's `execute()` loop, avoiding swallowed task cancellations.
- `OpenAIAdapter` and `AnthropicAdapter` both explicitly set `max_retries=0` and parse `Retry-After` headers (supporting both float seconds and RFC 9110 HTTP dates), keeping API retries cleanly separated from flaky retries.
- Clean static checks across the branch (`uv run pytest`: 57/57 passing, `uv run ruff check .`: 0 errors, `uv run pyrefly check`: 0 errors).

## Test coverage
`uv run pytest` passes all 57 unit tests (including all 22 new tests in `tests/unit/test_providers.py`). However, `test_providers.py` primarily covers happy paths plus one error case per adapter and `strict_capabilities=True`; non-strict `seed` stripping (`strict_capabilities=False`), most permanent/transient error branches (including Gemini transport errors), Anthropic/Gemini timeouts and cancellation, response edge cases (`empty choices`/`candidates`, Gemini `thought=True`, `include_raw_response`), `ProviderError` redaction integration, and genuine `ProviderRegistry` caching/cleanup remain uncovered (with `test_registry_aclose_cleanup` manually injecting into `_cached_adapters`).
