# Verify: Provider Adapter Interface, spec 0002, updated 2026-11-26
_Steps derived from spec 0002 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

## UI / manual
- [ ] Not applicable (logical provider adapter infrastructure) -> AC-1

## Commands
- [ ] `uv run pytest tests/unit/test_providers.py` -> 22 unit tests passing -> AC-1, AC-2, AC-3, AC-4, AC-5, AC-6
- [ ] `uv run ruff check .` -> clean lint check with zero errors -> AC-3
- [ ] `uv run pyrefly check` -> clean type check with zero errors -> AC-2

## Acceptance criteria coverage
- AC-1: Prompt normalization for strings and multi turn messages covered by `test_normalize_prompt_string` and `test_normalize_prompt_message_list`
- AC-2: Asynchronous execute method returning normalized response covered by `test_openai_adapter_success`, `test_anthropic_adapter_success`, and `test_gemini_adapter_success`
- AC-3: Dedicated adapter implementations for OpenAI, Anthropic, and Gemini covered by `OpenAIAdapter`, `AnthropicAdapter`, and `GeminiAdapter`
- AC-4: Deterministic error translation with transient retry flags and parsed retry after covered by `test_parse_retry_after_seconds`, `test_parse_retry_after_http_date`, `test_openai_adapter_rate_limit_error`, `test_anthropic_adapter_overloaded_529_transient_error`, and `test_gemini_adapter_resource_exhausted_error`
- AC-5: Upfront provider capability validation covered by `test_anthropic_seed_unsupported_strict_mode` and `test_temperature_out_of_bounds`
- AC-6: Provider registry resolution, connection cleanup, and client injection covered by `test_registry_missing_api_key_raises_auth_error`, `test_registry_custom_env_var`, `test_registry_client_injection`, and `test_registry_aclose_cleanup`
