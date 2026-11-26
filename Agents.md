# AGENTS.md

# PromptGuard — Agent Instructions

## 1. Project Overview

**PromptGuard** is a deterministic LLM regression-testing framework built in Python.

It enables engineering teams to test LLM-powered applications using YAML-defined test suites and deterministic assertions.

### Core workflow

YAML Test Suite → Validation → Provider Execution → Assertion Evaluation → SQLite Persistence → Regression Comparison → CI Report

### Primary objectives

- Detect behavioral regressions in LLM applications.
- Execute tests concurrently across multiple providers.
- Handle provider rate limits and transient API failures.
- Support configurable retries and flaky test detection.
- Evaluate responses using deterministic assertions only.
- Compare current results against previous CI runs.
- Generate machine-readable and human-readable reports.

### Fundamental principle

**The model output may be non-deterministic. The evaluation framework must be deterministic.**

---

## 2. Non-Negotiable Requirements

### No LLM Judges

PromptGuard MUST NOT use LLMs to evaluate other LLM outputs.

All evaluation must use deterministic methods:

- Exact string matching.
- Regex assertions.
- JSON Schema validation.
- JSONPath assertions.
- Rule-based evaluation.
- Numeric comparisons.
- Structural validation.

Never introduce:
- LLM-as-a-judge.
- Model-generated evaluation scores.
- Embedding-based semantic similarity.
- AI-generated pass/fail decisions.
- External AI evaluation services.

### Architectural constraints

1. Provider implementations must remain independent of the core execution engine.
2. All providers must follow a common adapter interface.
3. Assertions must be independent of provider implementations.
4. API retries and flaky-test retries must remain separate.
5. Every execution must produce traceable results.
6. SQLite is the initial persistence backend.
7. CI execution must not require a hosted PromptGuard service.
8. All execution must support bounded concurrency.
9. Configuration errors must be caught before API execution.
10. Do not silently ignore unsupported provider capabilities.

---

## 3. Technology Stack

Use the following stack unless a documented architectural decision changes it.

| Component | Technology |
|---|---|
| Language | Python 3.12+ |
| Package manager | uv |
| Async execution | asyncio |
| HTTP client | httpx |
| Data validation | Pydantic v2 |
| YAML | PyYAML |
| JSON Schema | jsonschema |
| CLI | Typer |
| Terminal output | Rich |
| Rate limiting | aiolimiter |
| Database | SQLite |
| ORM | SQLAlchemy 2.x |
| HTML templates | Jinja2 |
| Testing | pytest |
| Async testing | pytest-asyncio |
| Linting | Ruff |
| Type checking | Pyrefly |
| Build backend | Hatchling |

Provider integrations:

- OpenAI
- Anthropic
- Google Gemini

Use provider SDKs inside their respective adapters. Do not expose SDK-specific objects to the core framework.

---

## 4. Repository Architecture

Maintain the following logical separation:

```text
.
├── docs/
├── examples/
├── src/
│   └── promptguard/
│       ├── __init__.py
│       ├── cli.py
│       ├── config.py
│       ├── exceptions.py
│       ├── assertions/
│       │   ├── __init__.py
│       │   ├── base.py
│       │   ├── exact.py
│       │   ├── json_schema.py
│       │   ├── regex.py
│       │   ├── registry.py
│       │   └── rules.py
│       ├── core/
│       │   ├── __init__.py
│       │   ├── context.py
│       │   ├── executor.py
│       │   ├── loader.py
│       │   ├── models.py
│       │   ├── runner.py
│       │   └── scheduler.py
│       ├── execution/
│       │   ├── __init__.py
│       │   ├── concurrency.py
│       │   ├── flaky.py
│       │   ├── rate_limiter.py
│       │   └── retry.py
│       ├── integrations/
│       │   ├── __init__.py
│       │   ├── github.py
│       │   └── gitlab.py
│       ├── providers/
│       │   ├── __init__.py
│       │   ├── anthropic.py
│       │   ├── base.py
│       │   ├── gemini.py
│       │   ├── openai.py
│       │   └── registry.py
│       ├── reporting/
│       │   ├── __init__.py
│       │   ├── comparison.py
│       │   ├── generator.py
│       │   ├── html_report.py
│       │   ├── json_report.py
│       │   └── junit_report.py
│       └── storage/
│           ├── __init__.py
│           ├── database.py
│           ├── models.py
│           └── repository.py
├── tests/
│   ├── __init__.py
│   ├── e2e/
│   │   └── __init__.py
│   ├── integration/
│   │   └── __init__.py
│   └── unit/
│       └── __init__.py
├── pyproject.toml
└── Agents.md
```

### Module responsibilities

**core/**
- Suite orchestration.
- Configuration loading.
- Execution lifecycle.
- Test scheduling.
- Shared data models.

**providers/**
- Provider API communication.
- Request normalization.
- Response normalization.
- Provider capability detection.
- Provider-specific error translation.

**execution/**
- Concurrency management.
- Rate limiting.
- API retries.
- Flaky test retries.
- Timeout management.

**assertions/**
- Deterministic response evaluation.
- Assertion registration.
- Rule implementations.
- Scoring.

**storage/**
- SQLite connection management.
- ORM models.
- Transaction management.
- Run and attempt persistence.

**reporting/**
- Result aggregation.
- Baseline comparison.
- Regression detection.
- JSON, HTML and JUnit generation.

**integrations/**
- GitLab CI support.
- GitHub Actions support.

Do not mix responsibilities between modules.

---

## 5. Engineering Standards

### Python conventions

- Use type hints for public functions and classes.
- Prefer dataclasses or Pydantic models for structured data.
- Use descriptive names.
- Keep functions focused on one responsibility.
- Avoid unnecessary inheritance.
- Prefer composition over complicated class hierarchies.
- Use pathlib for filesystem operations.
- Use context managers for resource management.
- Avoid global mutable state.
- Avoid unnecessary abstractions.

### Async conventions

- Use asyncio for network execution.
- Use httpx.AsyncClient where appropriate.
- Do not block the event loop.
- Use asyncio.Semaphore for concurrency limits.
- Ensure provider-specific limits are independent.
- Implement graceful cancellation.
- Close HTTP clients and database resources correctly.

### Type safety

- Annotate public APIs.
- Avoid unnecessary Any.
- Use explicit types for provider requests and responses.
- Keep provider-specific types inside adapters.
- Validate untrusted configuration at boundaries.

### Error handling

- Use custom framework exceptions.
- Never swallow unexpected exceptions.
- Do not retry permanent errors.
- Preserve useful error context.
- Sanitize API credentials and sensitive information.
- Distinguish provider errors from assertion failures.

### Code quality

- Run Ruff before considering a task complete.
- Run Pyrefly type checking.
- Run relevant pytest tests.
- Avoid unnecessary dependencies.
- Avoid premature optimization.
- Do not introduce abstractions without a clear use case.

---

## 6. Provider Interface

Every provider must implement a common interface.

The normalized response should include:

- Response text.
- Provider name.
- Model identifier.
- Input token count, when available.
- Output token count, when available.
- Latency.
- Request ID, when available.
- Finish reason, when available.

Provider-specific capabilities must be explicit.

Examples:

- Seed support.
- Token usage availability.
- Supported generation parameters.
- Rate-limit metadata.

Never assume all providers support identical parameters.

Unsupported seed requests must generate an explicit warning or validation error according to configuration.

---

## 7. Execution and Retry Rules

### API retries

Retry only transient failures.

Retry candidates:

- HTTP 429.
- HTTP 500.
- HTTP 502.
- HTTP 503.
- HTTP 504.
- Connection failures.
- Transient timeouts.

Do not retry permanent authentication, authorization, invalid-request or unsupported-model errors.

Use:
- Exponential backoff.
- Random jitter.
- Retry-After support.
- Configurable maximum attempts.

Disable overlapping automatic SDK retries where possible so PromptGuard owns retry behavior.

### Flaky test retries

Flaky retries happen after a successful API response that fails assertions.

Example:

```yaml
flaky:
  enabled: true
  max_attempts: 3
  pass_threshold: 2
```

A flaky test must preserve individual attempt results.

Never confuse:
- API retry.
- Assertion retry.
- Final test status.

### Execution statuses

Support:

- PASS
- FAIL
- FLAKY
- ERROR
- SKIPPED

Infrastructure errors must never be silently counted as assertion failures or successful tests.

---

## 8. Assertion Engine Rules

Assertions must be deterministic and independently testable.

Initial assertion types:

- exact_match
- contains
- contains_any
- contains_all
- contains_none
- regex
- regex_not
- json_schema
- json_path_exists
- valid_json
- min_length
- max_length
- numeric_range
- numeric_equals

Every assertion must return a structured result containing:

- Assertion type.
- Pass/fail status.
- Expected value.
- Actual value, where appropriate.
- Failure explanation.
- Weight.
- Severity.

### Scoring

Use weighted assertion scores.

A critical assertion failure must be able to fail a test regardless of its aggregate score.

Identical evaluation inputs and configurations must always produce identical scores.

Do not introduce fuzzy scoring or probabilistic evaluation.

---

## 9. Database and Regression Rules

SQLite is the source of truth for local run history.

Primary entities:

- Runs.
- Test results.
- Attempts.
- Assertion results.

Requirements:

- Use SQLAlchemy 2.x.
- Use transactions for related writes.
- Enable SQLite WAL mode.
- Keep attempt history.
- Preserve baseline references.
- Support database migration as the schema evolves.
- Avoid storing sensitive raw responses unless configured.

### Regression comparison

Support:

- Previous compatible run.
- Explicit run ID.
- No baseline.

Compare:

- Pass rate.
- Aggregate score.
- Individual test outcomes.
- Latency.
- Token consumption.
- Flaky frequency.
- Newly introduced failures.
- Recovered tests.

Never compare incompatible test suites without clearly reporting the incompatibility.

Do not treat missing tests as passing tests.

---

## 10. Reporting and CI

Mandatory formats:

1. JSON.
2. HTML.
3. JUnit XML.

Reports must preserve enough information to investigate failures.

CLI exit codes:

| Code | Meaning |
|---|---|
| 0 | No blocking failures |
| 1 | Assertion failure or configured regression |
| 2 | Configuration error |
| 3 | Provider or infrastructure error |
| 4 | Internal framework error |

Flaky tests that satisfy their pass threshold do not automatically fail CI unless strict flaky mode is enabled.

Support:

- GitLab CI.
- GitHub Actions.

CI execution must work with local SQLite persistence and downloadable database artifacts.

Do not introduce a mandatory hosted backend.

---

## 11. Security Requirements

- Never hardcode API keys.
- Read credentials from environment variables.
- Never log secrets.
- Use safe YAML loading.
- Validate user-provided regex patterns.
- Apply request timeouts.
- Redact sensitive response data when configured.
- Sanitize error messages.
- Treat test inputs and model outputs as untrusted data.
- Do not execute arbitrary Python from YAML configurations.

---

## 12. Testing Requirements

Every module must have automated tests.

### Unit tests

- YAML validation.
- Configuration validation.
- Assertion evaluation.
- Scoring.
- Retry decisions.
- Flaky classification.
- Regression comparison.

### Integration tests

- Provider adapter contracts.
- Concurrent execution.
- Provider-specific rate limits.
- SQLite persistence.
- Report generation.

### End-to-end tests

Test the complete workflow:

```text
YAML
  → Validation
  → Execution
  → Provider Response
  → Assertions
  → Persistence
  → Comparison
  → Report
```

Use mocked HTTP responses for normal CI tests.

Real API tests must be explicitly opted into and must not run in ordinary unit-test pipelines.

Test failure scenarios, not just successful execution.

---

## 13. Development Roadmap

Implement in the following order.

### Phase 1 — Foundation

- Project setup.
- pyproject.toml.
- Package structure.
- Pydantic data models.
- YAML loader.
- Configuration validation.
- CLI skeleton.

### Phase 2 — Provider integrations

- Base provider interface.
- OpenAI adapter.
- Anthropic adapter.
- Gemini adapter.
- Normalized requests and responses.
- Error normalization.

### Phase 3 — Execution engine

- Async runner.
- Concurrent scheduling.
- Provider-specific rate limits.
- API retries.
- Flaky retries.
- Timeouts.
- Seed handling.

### Phase 4 — Evaluation engine

- Exact matching.
- Regex.
- JSON Schema.
- Rule registry.
- Assertion weighting.
- Score aggregation.

### Phase 5 — Persistence and reporting

- SQLite.
- SQLAlchemy models.
- Repository layer.
- Run history.
- Baseline selection.
- Regression comparison.
- JSON reports.
- HTML reports.
- JUnit XML.

### Phase 6 — Production readiness

- GitLab CI.
- GitHub Actions.
- End-to-end tests.
- Documentation.
- Packaging.
- Release preparation.

Do not skip foundational phases to implement visually impressive features.

---

## 14. Agent Working Instructions

Before implementing any feature:

1. Inspect the existing repository.
2. Read this file.
3. Identify the relevant module and its responsibilities.
4. Check existing interfaces before introducing new ones.
5. Understand dependencies and affected tests.
6. Implement the smallest complete solution.

After implementation:

1. Run relevant tests.
2. Run Ruff.
3. Run Pyrefly.
4. Fix regressions.
5. Update documentation where necessary.
6. Summarize changed files and verification results.

### Important restrictions

- Do not rewrite unrelated modules.
- Do not replace the selected technology stack without justification.
- Do not add dependencies unnecessarily.
- Do not create duplicate implementations.
- Do not introduce LLM judges.
- Do not silently change public APIs.
- Do not claim tests passed without executing them.
- Do not leave placeholder implementations presented as completed functionality.
- Do not fabricate provider capabilities.

If a requirement is ambiguous, inspect existing contracts and ask for clarification before making an irreversible architectural decision.

---

## 15. Definition of Done

A feature is complete only when:

- Its intended functionality works.
- Its public interfaces are typed.
- Relevant tests exist and pass.
- Error handling is implemented.
- Existing functionality remains intact.
- Documentation is updated where necessary.
- No unrelated changes are introduced.

### Final Engineering Principle

PromptGuard is infrastructure for testing AI systems.

Reliability, reproducibility, observability and explainability take priority over feature count or visual complexity.

**Build a framework that engineers can trust in CI, not merely a tool that produces attractive evaluation scores.**