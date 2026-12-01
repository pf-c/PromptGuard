# 0005. SQLite Persistence, Regression Comparison, and Reporting

**Date**: 2026-12-01
**Status**: Accepted

## Summary

This specification defines Phase 5 of PromptGuard: local SQLite persistence, deterministic baseline comparison, and report generation in JSON, HTML, and JUnit XML. It stores every suite run and its individual attempts locally so teams can track quality over time and fail continuous integration (CI) builds when a change introduces regressions. Raw model responses are omitted by default to protect sensitive data unless explicitly enabled.

## Requirements

**User stories**:
- As a CI operator, I want PromptGuard to save run results to a local SQLite database and compare against the latest compatible run so that regressions fail the pipeline automatically.
- As a test engineer, I want JSON, HTML, and JUnit XML reports generated from a run or from saved history so that both developers and CI dashboards can inspect failures.
- As a security engineer, I want raw model responses omitted from storage and reports by default so that sensitive prompt or output data does not leak into build artifacts.

**Acceptance criteria**:
- **AC-1**: `DatabaseManager` in `src/promptguard/storage/database.py` initializes a synchronous SQLAlchemy 2.x SQLite engine (default `.promptguard/promptguard.db`, overridable via `--db` or `PROMPTGUARD_DB`), creates parent directories when `create_if_missing=True`, enables `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, and `PRAGMA busy_timeout=5000` on connect, runs ordered `PRAGMA user_version` schema migrations on startup, and raises `StorageError` if `user_version` exceeds the supported schema version.
- **AC-2**: `RunRepository` in `src/promptguard/storage/repository.py` persists `SuiteExecutionResult` and `RunMetadata` across `runs`, `test_results`, `attempts`, and `assertion_results` inside a single SQLAlchemy transaction, returning detached frozen `RunRecord` dataclasses and recording `suite_hash`, `suite_signature`, optional git metadata (`git_commit`, `git_branch`), token totals, and `baseline_run_id`, while omitting `final_response_text`, `response_text`, `assertion_results.actual`, and raw `failure_reason` details (replacing `failure_reason` with a redacted notice and storing `response_sha256` and `response_length` instead) unless `store_responses=True` is explicitly configured.
- **AC-3**: Baseline selection runs before `SuiteRunner.run` starts and supports `auto` (selects the most recent non aborted run with matching `suite_name` and `suite_signature`, or `None` if none exist), explicit `<run_id>` (raises `ConfigurationError` if not found or if `suite_name` or `suite_signature` is incompatible unless `force_baseline=True`), and `none`.
- **AC-4**: `compare_runs` in `src/promptguard/reporting/comparison.py` compares the current `RunRecord` against a baseline `RunRecord` deterministically, computing `compatible`, `incompatibility_reason`, `pass_rate_delta`, `average_score_delta`, `latency_delta_ms`, `input_tokens_delta`, `output_tokens_delta`, `flaky_rate_delta`, and sorted `new_failures`, `recovered_tests`, `added_tests`, and `removed_tests` (never treating missing tests as passing, and treating `PASS` or `FLAKY` transitioning to `SKIPPED` as a failure in `new_failures`), and flags `regression_detected=True` when `new_failures` is non empty or `average_score_delta < -score_drop_threshold` (default `0.05`).
- **AC-5**: `ReportGenerator` in `src/promptguard/reporting/generator.py` produces byte identical deterministic JSON (`json_report.py`), Jinja2 HTML with `autoescape=True` (`html_report.py`), and JUnit XML via `xml.etree.ElementTree` (`junit_report.py`, mapping each `(test_id, provider_id)` to `<testcase classname="{provider_id}:{model}" name="{test_id}">`, `FLAKY` as passing with `<system-out>` unless `strict_flaky=True`) without wall clock `generated_at` timestamps, escaping all untrusted model outputs, omitting raw response text unless `store_responses=True`, and wrapping filesystem `OSError` into `PromptGuardError`.
- **AC-6**: `promptguard run` resolves `--baseline` (default `auto`) before execution, supports `--db`, `--baseline` (`auto` | `<run_id>` | `none`), `--force-baseline`, `--store-responses`, `--score-drop-threshold` (float `>= 0.0`, default `0.05`), `--report-dir`, `--json <path>`, `--html <path>`, and `--junit <path>`, persists the run, renders any requested reports (`report.json`, `report.html`, `report.junit.xml` under `--report-dir`), prints regression summary in Rich output, and exits with `ExitCode.PROVIDER_ERROR` (`3`) taking precedence over `ExitCode.ASSERTION_FAILURE` (`1`) when a regression or test failure occurs.
- **AC-7**: Standalone CLI subcommands `promptguard history`, `promptguard compare`, and `promptguard report` fail with `ExitCode.CONFIG_ERROR` (`2`) if the database file does not exist, and otherwise support paginated run listing (newest first), pairwise run comparison (respecting compatibility checks, `--force-baseline`, and `--score-drop-threshold`), and report regeneration (defaulting to `.promptguard/reports/<run_id>` when no format flag is given, with `--force-baseline` and `--score-drop-threshold`).
- **AC-8**: Database connection, migration, or query failures surface as `StorageError` (mapped to `ExitCode.INTERNAL_ERROR`, or `ExitCode.CONFIG_ERROR` for missing database files or invalid baseline IDs) without swallowing exceptions or leaking credentials.

## Decision

**Chosen option**: Option 1: Synchronous SQLAlchemy 2.x with `sqlite3`, `PRAGMA user_version` migrations, and Jinja2 plus `xml.etree.ElementTree` reporting.

Persist execution results synchronously in a single SQLite transaction after `SuiteRunner.run` completes, compare against an auto selected or explicit compatible baseline, and generate deterministic JSON, HTML, and JUnit XML reports on demand.

**Implementation skills**: `python-best-practices` (local, `.agents/skills/python-best-practices/`) · `python-pytest` (local, `.agents/skills/python-pytest/`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:
- `runs`: PK `id` (TEXT, UUID4 string), `suite_name` (TEXT, indexed), `suite_hash` (TEXT, SHA256 of canonical suite config), `suite_signature` (TEXT, SHA256 of sorted `(test_id, provider_id, model)` tuples), `started_at` (DATETIME UTC), `finished_at` (DATETIME UTC), `duration_ms` (REAL), `aborted` (BOOLEAN), `pass_rate` (REAL), `average_score` (REAL), `total_tests` (INTEGER), `passed_count` (INTEGER), `failed_count` (INTEGER), `flaky_count` (INTEGER), `error_count` (INTEGER), `skipped_count` (INTEGER), `total_input_tokens` (INTEGER), `total_output_tokens` (INTEGER), `baseline_run_id` (TEXT, nullable FK to `runs.id`, `ON DELETE SET NULL`), `git_commit` (TEXT, nullable), `git_branch` (TEXT, nullable), `store_responses` (BOOLEAN, default `False`).
- `test_results`: PK `id` (INTEGER autoincrement), `run_id` (TEXT, FK to `runs.id`, `ON DELETE CASCADE`, indexed), `test_id` (TEXT), `provider_id` (TEXT), `provider` (TEXT), `model` (TEXT), `status` (TEXT), `score` (REAL, nullable), `duration_ms` (REAL), `input_tokens` (INTEGER, nullable), `output_tokens` (INTEGER, nullable), `final_response_text` (TEXT, nullable), `response_sha256` (TEXT, nullable), `response_length` (INTEGER, nullable). Unique constraint on `(run_id, test_id, provider_id)`.
- `attempts`: PK `id` (INTEGER autoincrement), `test_result_id` (INTEGER, FK to `test_results.id`, `ON DELETE CASCADE`, indexed), `attempt_number` (INTEGER), `api_attempts` (INTEGER), `status` (TEXT), `passed` (BOOLEAN, nullable), `score` (REAL, nullable), `failure_reason` (TEXT, nullable), `error_type` (TEXT, nullable), `error_message` (TEXT, nullable), `duration_ms` (REAL), `input_tokens` (INTEGER, nullable), `output_tokens` (INTEGER, nullable), `request_id` (TEXT, nullable), `finish_reason` (TEXT, nullable), `latency_ms` (REAL, nullable), `response_text` (TEXT, nullable).
- `assertion_results`: PK `id` (INTEGER autoincrement), `attempt_id` (INTEGER, FK to `attempts.id`, `ON DELETE CASCADE`, indexed), `assertion_type` (TEXT), `passed` (BOOLEAN), `expected` (TEXT, nullable), `actual` (TEXT, nullable), `failure_reason` (TEXT, nullable), `weight` (REAL), `critical` (BOOLEAN), `severity` (TEXT).

**CLI and internal API surface**:

| Surface | Kind | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `DatabaseManager` | Python class | `db_path: Path` | SQLAlchemy `Session` context | Local file | `StorageError` |
| `RunRepository.save_run` | Python method | `SuiteExecutionResult`, `RunMetadata` | `RunRecord` (`id: str`) | Local file | `StorageError` |
| `RunRepository.resolve_baseline` | Python method | `suite_name`, `suite_signature`, `baseline: str`, `force: bool` | `RunRecord \| None` | Local file | `ConfigurationError` (missing or incompatible), `StorageError` |
| `compare_runs` | Python function | `current: RunRecord`, `baseline: RunRecord`, `score_drop_threshold: float` | `ComparisonResult` | None | None |
| `ReportGenerator.generate` | Python method | `RunRecord`, `ComparisonResult \| None`, format paths | Written report files | Local file | `PromptGuardError` |
| `promptguard run` | CLI command | `--db`, `--baseline`, `--force-baseline`, `--store-responses`, `--score-drop-threshold`, `--report-dir`, `--json`, `--html`, `--junit` | Rich table + reports + `ExitCode` | Local file | `1` (regression or fail), `2` (bad baseline or config), `3` (provider), `4` (storage or internal) |
| `promptguard history` | CLI command | `--db`, `--suite`, `--limit` (default `20`), `--offset` (default `0`) | Rich table of runs | Local file | `4` (`StorageError`) |
| `promptguard compare` | CLI command | `current_run_id`, `baseline_run_id`, `--db`, `--force-baseline`, `--score-drop-threshold` | Rich diff summary + `ExitCode` | Local file | `1` (regression), `2` (missing or incompatible) |
| `promptguard report` | CLI command | `run_id`, `--db`, `--baseline`, `--force-baseline`, `--score-drop-threshold`, `--report-dir`, `--json`, `--html`, `--junit` | Written report files | Local file | `2` (run or DB not found), `4` (`StorageError` or `PromptGuardError`) |

**Value sourcing**:

| Action | Value produced or displayed | Source |
|---|---|---|
| `save_run` | `RunMetadata` (`started_at`, `finished_at`, `suite_hash`, `suite_signature`, `git_commit`, `git_branch`, `store_responses`) | Caller wraps `SuiteRunner.run` with UTC timestamps; `suite_hash` is SHA256 of canonical `TestSuiteConfig` JSON; `suite_signature` is SHA256 of canonical JSON of sorted `(test_id, provider_id, model)` 3 tuples; `git_*` from `git rev-parse` (`None` if unavailable) |
| `save_run` | `pass_rate`, `average_score` | `pass_rate = (passed_count + flaky_count) / total_tests` (`0.0` if `0`); `average_score` = mean of non `None` `test_results.score` (`0.0` if none) |
| `save_run` | `test_results.{input,output}_tokens`, `runs.total_*_tokens` | Sum of `response.{input,output}_tokens` across all `attempts` for that test (treating `None` as `0`); `runs.total_*_tokens` sums across `test_results` |
| `save_run` | `attempts.latency_ms`, `attempts.duration_ms` | `NormalizedResponse.latency_ms` (`None` if no response) and `AttemptRecord.duration_ms` |
| `save_run` | `assertion_results.{expected,actual}` | Serialized via `json.dumps(..., default=str, sort_keys=True)` when non `None`; `actual` and `failure_reason` redacted when `store_responses=False` |
| `save_run` | `score` on `test_results` | `score` from the final `AttemptRecord.evaluation` (or `None` when status is `ERROR` or `SKIPPED`) |
| `save_run` | `response_sha256`, `response_length` | Computed from `final_response.text` even when `store_responses=False` |
| `compare_runs` | `latency_delta_ms`, `{input,output}_tokens_delta`, `flaky_rate_delta` | `current.duration_ms - baseline.duration_ms`, `current.total_*_tokens - baseline.total_*_tokens`, and `(current.flaky_count / current.total_tests) - (baseline.flaky_count / baseline.total_tests)` (`0.0` if `total_tests == 0`) |
| `compare_runs` | `new_failures`, `recovered_tests` | `new_failures`: baseline `PASS` or `FLAKY` and current `FAIL`, `ERROR`, or `SKIPPED`; `recovered_tests`: baseline `FAIL` or `ERROR` and current `PASS` or `FLAKY` |
| `compare_runs` | `added_tests`, `removed_tests` | Sorted set difference of `(test_id, provider_id)` keys between current and baseline |
| `compare_runs` | `compatible`, `incompatibility_reason`, `regression_detected` | `compatible` checks matching `suite_name` and `suite_signature`; `regression_detected` is `True` when `len(new_failures) > 0` or `average_score_delta < -score_drop_threshold` |
| `promptguard run` | `db_path` | `--db` CLI flag, else `PROMPTGUARD_DB` env var, else `.promptguard/promptguard.db` |

**Key invariants**:
- Every run write (`runs`, `test_results`, `attempts`, `assertion_results`) executes inside one atomic SQLite transaction, and `RunRepository` returns detached frozen dataclasses (`RunRecord`, `TestResultRecord`, `AttemptRecord`, `AssertionResultRecord`) so callers never hit `DetachedInstanceError`.
- When `store_responses` is `False` (the default), `final_response_text`, `response_text`, `assertion_results.actual`, and raw `failure_reason` details are redacted (`None` or a generic redacted message) in SQLite and omitted from generated reports.
- Missing tests (`removed_tests`) are never counted as passing in `compare_runs`, and `PASS` or `FLAKY` transitioning to `SKIPPED` counts as a regression in `new_failures`.
- Incompatible suites (`suite_name` or `suite_signature` mismatch) raise `ConfigurationError` on explicit `--baseline` before `SuiteRunner.run` starts unless `--force-baseline` is passed, and `aborted=True` or incompatible runs are skipped in `auto` mode.
- All HTML templates use Jinja2 `autoescape=select_autoescape(["html", "xml"])` so untrusted model outputs cannot inject scripts, and reports omit wall clock timestamps for byte identical determinism.

**Security model**:
- Local file access only; no hosted service or network calls in storage or reporting.
- Raw prompts and responses are excluded from SQLite and reports by default (`store_responses=False`).
- All error messages stored in `attempts.error_message` pass through `sanitize_error_message` before persistence.
- Untrusted model outputs and test IDs are escaped in HTML (Jinja2 autoescape) and XML (`xml.etree.ElementTree` text escaping).

**Configuration required**:
- `PROMPTGUARD_DB`: Optional path to the SQLite database file (defaults to `.promptguard/promptguard.db`).

**Critical test scenarios**:
- Happy path: `promptguard run` executes a suite, persists `runs` and child rows in SQLite with WAL mode, auto selects the previous compatible run on a second run, and writes JSON, HTML, and JUnit XML reports, verifying **AC-1**, **AC-2**, **AC-3**, **AC-5**, **AC-6**.
- Redaction default: `save_run` with `store_responses=False` stores `response_sha256` and `response_length` while leaving `final_response_text`, `response_text`, and `assertion_results.actual` as `None` in SQLite and reports, verifying **AC-2**, **AC-5**.
- Regression detection: `compare_runs` detects a `PASS` to `FAIL` transition or an `average_score_delta` worse than `-score_drop_threshold` and causes `promptguard run` to exit with code `1`, verifying **AC-4**, **AC-6**.
- Incompatible baseline: `promptguard run --baseline <other_id>` fails with exit code `2` when `suite_signature` differs and `--force-baseline` is absent, while `--baseline auto` skips incompatible runs, verifying **AC-3**, **AC-6**, **AC-8**.
- Schema migration: Opening a database with `PRAGMA user_version = 0` runs migration `v1` cleanly and sets `user_version = 1`, verifying **AC-1**.
- Standalone CLI: `promptguard history`, `promptguard compare`, and `promptguard report` query paginated history, compare two runs, and regenerate reports, verifying **AC-7**.

## Build plan

*Note on build approach*: No project wide build approach was declared in `docs/scope/scope.md` or `AGENTS.md`, so this plan uses end to end Tracer Bullet slices (core storage first, then comparison, then reporting, then CLI wiring).

1. Add `sqlalchemy>=2.0` and `jinja2>=3.1` to `pyproject.toml`, add `StorageError` to `src/promptguard/exceptions.py`, and implement `DatabaseManager` with WAL mode and `PRAGMA user_version` migrations plus ORM models in `src/promptguard/storage/`, satisfies **AC-1**, **AC-8**
2. Implement `RunRepository` (`save_run`, `get_run`, `list_runs`, `resolve_baseline`) with atomic transactions, `store_responses` redaction, and `suite_signature` compatibility checks, satisfies **AC-2**, **AC-3**, **AC-8**
3. Implement `compare_runs` and `ComparisonResult` in `src/promptguard/reporting/comparison.py` with delta metrics, missing test handling, and regression threshold detection, satisfies **AC-4**
4. Implement `json_report.py`, `html_report.py` (Jinja2 with `autoescape=True`), `junit_report.py` (`xml.etree.ElementTree`), and `ReportGenerator` in `src/promptguard/reporting/`, satisfies **AC-5**
5. Wire persistence, baseline comparison, and report flags into `promptguard run` and add `history`, `compare`, and `report` subcommands in `src/promptguard/cli.py`, satisfies **AC-6**, **AC-7**, **AC-8**
6. Add unit and integration tests in `tests/unit/` and `tests/integration/` covering migrations, transactions, redaction, baseline resolution, regression comparison, report schemas, and CLI exit codes, satisfies **AC-1** through **AC-8**

## Consequences

**Positive**:
- CI pipelines gain deterministic regression gating and downloadable SQLite history with zero external infrastructure.
- Sensitive model outputs stay out of SQLite and reports by default while preserving hashes and lengths for auditability.
- All three required report formats (JSON, HTML, JUnit XML) work both during `run` and offline via `report`.

**Negative / tradeoffs**:
- Adding `sqlalchemy` and `jinja2` increases the package install footprint.
- Synchronous SQLAlchemy writes happen after `SuiteRunner.run` completes rather than streaming per test, so an abrupt process kill mid suite does not save partial attempts.
- Simple `PRAGMA user_version` SQL migrations require disciplined manual migration scripts if the schema changes frequently.

**Neutral**:
- Existing `SuiteRunner` remains pure and storage agnostic; `cli.py` (or a thin service wrapper) coordinates persistence after execution.

## Follow-up

- [ ] Enroll Phase 5 in `docs/scope/scope.md` if you want scope tracking for these build tasks.
- [ ] Run `uv sync` after adding `sqlalchemy>=2.0` and `jinja2>=3.1` to `pyproject.toml`.
