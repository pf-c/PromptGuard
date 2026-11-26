# Rationale: Provider Adapter Interface and Normalized Execution Models

## Context

PromptGuard evaluates language model applications by running test cases across multiple providers concurrently and verifying outputs using deterministic assertions. Phase 1 established the foundation architecture, configuration validation, and test suite schema. Phase 2 requires designing the provider adapter interface and normalized data structures that bridge test cases to model APIs.

Different model providers employ conflicting request schemas, authentication headers, response bodies, and error formatting. For instance, OpenAI accepts system messages inline within its message array, Anthropic isolates system prompts into a dedicated top level parameter, and Gemini models accept structured content objects with parts. Furthermore, token usage structures, stop reason strings, and rate limit error representations differ significantly across vendors.

Without an isolated adapter layer and strict normalization, vendor dependencies and response quirks would leak into the core execution engine, rate limiters, and assertion evaluation modules. PromptGuard must enforce a uniform interface where adapters convert vendor responses into standardized, immutable domain models while isolating SDK objects.

## Options considered

### Option 1: Official Provider Client Libraries Isolated Inside Adapter Classes (Chosen)

This option implements provider adapters using official vendor client libraries (openai, anthropic, and google-genai). Each adapter initializes its respective async client using environment variables specified in configuration. The adapter transforms normalized requests into SDK calls, captures SDK exceptions, and returns standard PromptGuard response objects.

**Pros**:
- Official SDKs handle streaming protocols, connection pools, and API endpoint evolutions natively.
- Clean integration with official typing definitions and request builders.
- Easy to test with established SDK mocking patterns.

**Cons**:
- Adds external dependencies for vendor libraries to the project.
- Requires disabling automatic SDK retries so PromptGuard maintains control of retry policies.

### Option 2: Direct Asynchronous HTTP Requests Using httpx

This option implements adapters without vendor SDKs, issuing raw JSON HTTP requests through `httpx.AsyncClient` directly to vendor REST endpoints.

**Pros**:
- Zero vendor SDK dependencies; only requires `httpx`.
- Complete low level control over socket connections, headers, and payload bytes.

**Cons**:
- High maintenance overhead for keeping payload structures, token usage paths, and authentication methods synchronized with each vendor release.
- Reinvents multipart formatting, message serialization, and custom vendor header parsing.

### Option 3: Universal Third Party LLM Abstraction Wrapper

This option adopts an off the shelf multi provider library (such as LiteLLM) to perform provider calls.

**Pros**:
- Provides ready made unified request and response mappings across dozens of providers.

**Cons**:
- Introduces a large dependency with potential transitive vulnerabilities and unpredictable version churn.
- Obscures vendor specific error details and rate limit headers necessary for PromptGuard deterministic retry logic.
- Violates the core principle of maintaining independent adapter implementations under framework ownership.

## Rationale

Option 1 provides the optimal balance of engineering reliability, maintainability, and clean architectural separation. Utilizing official vendor libraries delegates low level protocol nuances to the vendors themselves, while enclosing them within adapter classes satisfies PromptGuard requirement that vendor specific objects never reach the core framework.

By defining frozen, immutable dataclasses for requests and responses, PromptGuard guarantees that assertion runners and persistence repositories operate on predictable data structures regardless of which model generated the response.

Error handling is designed with a strict taxonomy separating transient errors from permanent errors. The execution engine must not guess whether a failure warrants a retry. Classifying rate limits and server errors with an explicit `is_retryable = True` attribute ensures that the retry scheduler behaves deterministically.

## References

### Project sources
- `AGENTS.md`: Section 2 (Non Negotiable Requirements), Section 4 (Repository Architecture), and Section 6 (Provider Interface).
- `docs/specs/0001-promptguard-foundation-architecture/index.md`: Foundation architecture and test suite configuration schema.
- `.agents/skills/python-best-practices/`: Software engineering standards for dataclasses and type safety.
- `.agents/skills/python-async-best-practices/`: Asynchronous programming and resource cleanup discipline.

### Verified external documentation
- OpenAI Python SDK documentation: [OpenAI Python GitHub](https://github.com/openai/openai-python)
- Anthropic Python SDK documentation: [Anthropic Python GitHub](https://github.com/anthropics/anthropic-sdk-python)
- Google GenAI Python SDK documentation: [Google GenAI Python GitHub](https://github.com/googleapis/python-genai)
- PyPI package reference for OpenAI: [OpenAI PyPI](https://pypi.org/project/openai/)
- PyPI package reference for Anthropic: [Anthropic PyPI](https://pypi.org/project/anthropic/)
- PyPI package reference for Google GenAI: [Google GenAI PyPI](https://pypi.org/project/google-genai/)
