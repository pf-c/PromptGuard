# PromptGuard Scope

## At a glance

| Feature                        | Status | Spec                                                          |
| ------------------------------ | ------ | ------------------------------------------------------------- |
| Async execution engine         | done    | [0003](../specs/0003-async-execution-engine/index.md)         |
| Deterministic assertion engine | done    | [0004](../specs/0004-deterministic-assertion-engine/index.md) |
| Persistence and reporting      | done    | [0005](../specs/0005-persistence-and-reporting/index.md)      |
| CI integrations                | done    | [0006](../specs/0006-ci-integrations/index.md)                |
| End to end test suite          | done    |                                                               |
| Documentation and release prep | done    |                                                               |

## Async execution engine (done)

Wire the async runner, concurrency scheduler, rate limiter, and retry policies to dispatch normalized requests through the Phase 2 provider adapters.

**Spec**: [0003](../specs/0003-async-execution-engine/index.md)
**Done when**: Concurrent suite execution runs across providers with independent rate limits, separate transient API retries and flaky assertion retries, clean resource teardown, and CLI `run` exit codes.

- [x] Design it (spec)
- [x] Build it: /develop async execution engine (`code in src/promptguard/core/, src/promptguard/execution/, src/promptguard/cli.py`)
  - Configuration and execution models: add `aiolimiter`, `RateLimitConfig`, concurrency/rate limit config fields, and execution result dataclasses (covers **AC-1**, **AC-2**, **AC-5**)
  - Execution controls: implement `ConcurrencyController`, `ProviderRateLimiter`, `RetryPolicy`, and `FlakyPolicy` (covers **AC-2**, **AC-3**, **AC-4**, **AC-5**)
  - Runner and CLI wiring: implement `ExecutionContext`, `schedule_suite`, `TestExecutor`, `SuiteRunner`, and CLI `run` exit codes (covers **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**, **AC-8**)
  - Automated tests: add unit and integration tests for concurrency, rate limits, retries, flaky separation, cancellation, and CLI `run` (covers **AC-1** through **AC-8**)
- [x] Verify it: /check verify async execution engine
- [x] Test it: /test async execution engine

## Deterministic assertion engine (done)

Implement deterministic evaluators for all 14 YAML assertion types, weighted scoring and severity rules, and wire `evaluate_assertions` as the default evaluator in `SuiteRunner.run`.

**Spec**: [0004](../specs/0004-deterministic-assertion-engine/index.md)
**Done when**: All 14 assertion types evaluate deterministically with per assertion records, weighted scoring, strict JSON and numeric parsing, and `SuiteRunner.run` uses the real evaluator by default.

- [x] Design it (spec)
- [x] Build it: /develop deterministic assertion engine (`code in src/promptguard/assertions/, src/promptguard/config.py, src/promptguard/core/models.py, src/promptguard/core/runner.py`)
  - Assertion models and scoring: define `AssertionResult`, extend `EvaluationOutcome`, and implement `evaluate_assertions` (covers **AC-1**, **AC-2**, **AC-6**)
  - Rule evaluators and registry: tighten JSONPath validation in `config.py`, implement all 14 rule evaluators, and register them in `AssertionRegistry` (covers **AC-3**, **AC-4**, **AC-5**)
  - Runner wiring and tests: default `SuiteRunner.run` to `evaluate_assertions` and add unit and integration tests (covers **AC-1** through **AC-7**)
- [x] Verify it: /check verify deterministic assertion engine
- [x] Test it: /test deterministic assertion engine

## Persistence and reporting (done)

Persist suite runs and attempts to local SQLite with WAL mode, compare runs against compatible baselines for deterministic regression gating, and generate JSON, HTML, and JUnit XML reports.

**Spec**: [0005](../specs/0005-persistence-and-reporting/index.md)
**Done when**: Runs persist atomically in SQLite with responses redacted by default, compatible baseline comparison gates regressions deterministically, JSON/HTML/JUnit reports generate cleanly, and `run`, `history`, `compare`, and `report` CLI commands work end to end.

- [x] Design it (spec)
- [x] Build it: /develop persistence and reporting (`code in src/promptguard/storage/, src/promptguard/reporting/, src/promptguard/cli.py, pyproject.toml`)
  - SQLite storage and migrations: add `sqlalchemy` and `jinja2` to `pyproject.toml`, `StorageError`, `DatabaseManager` with WAL mode and `PRAGMA user_version` migrations, ORM models, and `RunRepository` (covers **AC-1**, **AC-2**, **AC-3**, **AC-8**)
  - Regression comparison: implement `compare_runs` and `ComparisonResult` with delta metrics, `SKIPPED` regression handling, and compatibility checks (covers **AC-4**)
  - Report generators: implement deterministic JSON, Jinja2 HTML (`autoescape=True`), and JUnit XML (`xml.etree.ElementTree`) reports via `ReportGenerator` (covers **AC-5**)
  - CLI wiring and tests: wire persistence, baseline, and report flags into `run`, add `history`, `compare`, and `report` commands, and add unit and integration tests (covers **AC-1** through **AC-8**)
- [x] Verify it: /check verify persistence and reporting
- [x] Test it: /test persistence and reporting

## CI integrations (done)

Add GitHub Actions and GitLab CI support so teams can run PromptGuard in CI, upload SQLite history artifacts, and surface regression summaries.

**Spec**: [0006](../specs/0006-ci-integrations/index.md)
**Done when:** `src/promptguard/integrations/github.py` and `src/promptguard/integrations/gitlab.py` are implemented with tests, and starter CI workflow templates exist for GitHub Actions and GitLab CI.

- [x] Design it (spec)
- [x] Build it: /develop ci integrations (`code in src/promptguard/integrations/, src/promptguard/cli.py, examples/ci/, .github/workflows/`)
  - [x] CI detection and summary formatting: implement `CIEnvironment`, `detect_ci_environment`, escaping, and `format_markdown_summary` in `src/promptguard/integrations/base.py` (covers **AC-1**, **AC-3**, **AC-4**)
  - [x] Provider emitters and CLI wiring: implement `github.py` and `gitlab.py` emitters and wire `--ci`, `--no-ci`, `--ci-summary`, git fallback, and warning handling into `promptguard run` (covers **AC-2**, **AC-3**, **AC-4**, **AC-5**)
  - [x] Workflow templates and live CI: add `examples/ci/github-actions.yml`, `examples/ci/gitlab-ci.yml`, and `.github/workflows/ci.yml` targeting Python 3.13 with artifact persistence and mocked self check (covers **AC-6**, **AC-7**)
  - [x] Automated tests: add unit and integration tests for detection, escaping, redaction, error handling, CLI flags, and YAML templates, plus isolate CI env vars in existing CLI fixtures (covers **AC-1** through **AC-7**)
- [x] Verify it: /check verify ci integrations
- [x] Test it: /test ci integrations

## End to end test suite (done)

Test the complete workflow from YAML loading through provider execution, deterministic assertions, SQLite persistence, baseline comparison, and report generation using mocked HTTP responses.

**Done when:** `tests/e2e/` covers passing, failing, flaky, and regression scenarios end to end with mocked HTTP responses and no live API calls in default CI runs.

- [x] Build it: `/develop end to end test suite` (`code in tests/e2e/`)

## Documentation and release prep (done)

Write user documentation, verify package builds from `pyproject.toml`, and complete release preparation checks.

**Done when:** `README.md` documents installation, YAML suites, CLI commands, and CI usage, `uv build` produces clean distributions, and release checks pass.

- [x] Build it: `/develop documentation and release prep` (`README.md`, `pyproject.toml`)
