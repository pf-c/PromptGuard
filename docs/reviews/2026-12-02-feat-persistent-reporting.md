# Review, feat/persistent-reporting, 2026-12-02

**Reviewed by**: Gemini (fresh review subagent)
**Scope**: 52 files (46 tracked + 6 untracked, excluding this review file), feat/persistent-reporting vs main (`af8ec445e223237e2eafdbfa29f068bc29ed5156`)
**Verdict**: Changes requested

## Summary
This branch delivers PromptGuard's Phase 3 async execution engine, Phase 4 deterministic assertion engine, and Phase 5 SQLite persistence, baseline comparison, and reporting suite (`JSON`, autoescaped `HTML`, `JUnit XML`), wired through the `run`, `history`, `compare`, and `report` CLI commands. Overall engineering quality is high: module boundaries stay clean, async concurrency and cancellation cleanup are carefully handled, raw model outputs are redacted by default across storage and reports, and all 198 pytest tests, Ruff, and Pyrefly pass. One major configuration-vs-storage invariant gap must be fixed before merge: duplicate provider IDs in `defaults.providers` or `test.providers` pass YAML validation, execute duplicate API calls, and then crash `RunRepository.save_run` on the `test_results` uniqueness constraint with exit code `4`.

## Major
### 🟠 Duplicate provider IDs in test or default lists pass validation and crash `save_run`, `src/promptguard/config.py:470-495`
**Problem**: `TestSuiteConfig._validate_integrity` rejects duplicate `id` values in `self.providers` and `self.tests`, and checks that referenced provider IDs exist, but does not check for duplicates within `defaults.providers` or `test.providers` (for example, `providers: ["p1", "p1"]`). `schedule_suite` therefore emits duplicate `(test_id, provider_id)` items, `SuiteRunner.run` executes both API calls, and `RunRepository.save_run` fails on `uq_test_results_run_test_provider` (`UNIQUE constraint failed: test_results.run_id, test_results.test_id, test_results.provider_id` in `src/promptguard/storage/models.py:67-74`), raising `StorageError` and exiting with code `4` (`compare_runs` in `src/promptguard/reporting/comparison.py:68-69` also silently overwrites duplicate `(test_id, provider_id)` keys).
**Why it matters**: Violates `AGENTS.md` §2 ("Configuration errors must be caught before API execution"), wastes paid LLM API calls on invalid suite definitions, and discards the entire run record in SQLite.
**Suggested fix**: Reject duplicate provider IDs in `defaults.providers` and each `test.providers` inside `TestSuiteConfig._validate_integrity`, and add regression tests in `tests/unit/test_config_and_loader.py`.

## Minor
### 🟡 `PRAGMA journal_mode=WAL` executes before `PRAGMA busy_timeout=5000`, `src/promptguard/storage/database.py:32-40`
**Problem**: `_configure_sqlite_pragmas` executes `PRAGMA journal_mode=WAL` on line 36 before `PRAGMA busy_timeout=5000` on line 38.
**Why it matters**: Setting or switching WAL mode on a SQLite database requires acquiring a lock; if two processes open or initialize the database concurrently, `PRAGMA journal_mode=WAL` runs with a `0` ms busy timeout and can fail immediately with `OperationalError: database is locked` instead of waiting up to 5000 ms.
**Suggested fix**: Move `cursor.execute("PRAGMA busy_timeout=5000")` before `PRAGMA journal_mode=WAL` in `_configure_sqlite_pragmas`.

### 🟡 SQLite URL string interpolation breaks on `#` or `?` in paths, `src/promptguard/storage/database.py:77`
**Problem**: `DatabaseManager.__init__` builds the SQLAlchemy connection string with `f"sqlite:///{resolved.as_posix()}"`.
**Why it matters**: SQLAlchemy's URL parser treats `#` as a fragment delimiter and `?` as query parameters, silently truncating or corrupting database paths containing those characters (for example, `dir#1/test?v=1.db` resolves its database path to `dir#1/test` or `dir`).
**Suggested fix**: Build file-backed URLs with `sqlalchemy.engine.URL.create("sqlite", database=resolved.as_posix())`.

### 🟡 Non-finite `--score-drop-threshold` (`NaN` / `Inf`) bypasses validation and emits invalid JSON, `src/promptguard/cli.py:199-205`
**Problem**: Both `_validate_threshold_or_exit` (`src/promptguard/cli.py:199-205`) and `compare_runs` (`src/promptguard/reporting/comparison.py:51-52`) only check `score_drop_threshold < 0.0`, which evaluates to `False` for `float("nan")` and `float("inf")`.
**Why it matters**: Passing `--score-drop-threshold nan` silently disables score-drop regression detection (`average_score_delta < -nan` is always `False`), and both `nan` and `inf` cause `json.dumps` in `src/promptguard/reporting/json_report.py:144` (default `allow_nan=True`) to write non-RFC-8259 `NaN` / `Infinity` tokens into `report.json`.
**Suggested fix**: Reject `not math.isfinite(score_drop_threshold) or score_drop_threshold < 0.0` in `_validate_threshold_or_exit` and `compare_runs`, and pass `allow_nan=False` in `render_json_report`.

### 🟡 `resolve_baseline` does not normalize `before_started_at` to UTC, `src/promptguard/storage/repository.py:521-522`
**Problem**: `save_run` normalizes `started_at` with `_ensure_utc(metadata.started_at)` before storing naive UTC strings in SQLite, but `resolve_baseline` compares `RunRow.started_at < before_started_at` without passing `before_started_at` through `_ensure_utc`.
**Why it matters**: Because SQLAlchemy's SQLite `DateTime` dialect strips `tzinfo` without converting offsets when formatting bind parameters, passing a non-UTC timezone-aware `datetime` (such as `+05:30`) compares local wall-clock strings against UTC strings and can select runs that started after `before_started_at`. (Strict `<` also excludes earlier runs if two runs share an identical microsecond `started_at`.)
**Suggested fix**: Normalize `before_started_at` with `_ensure_utc(before_started_at)` before applying the filter in `RunRepository.resolve_baseline`.

### 🟡 Broken `$ref` in `json_schema` raises an unhandled referencing error (`exit 4`) instead of a config error, `src/promptguard/assertions/json_schema.py:239-245`
**Problem**: `JsonSchemaAssertion._validate_json_schema` (`src/promptguard/config.py:260-266`) calls `validator_cls.check_schema`, which passes for unresolvable local references such as `{"$ref": "#/$defs/Missing"}`, and `evaluate_json_schema` (`src/promptguard/assertions/json_schema.py:239-245`) only catches `ValidationError`.
**Why it matters**: At evaluation time, `validator.validate(data)` raises `jsonschema.exceptions._WrappedReferencingError`, which aborts the `TaskGroup` and exits with `ExitCode.INTERNAL_ERROR` (`4`) instead of failing configuration validation upfront or raising `ConfigurationError` (`2`).
**Suggested fix**: Catch `jsonschema.exceptions.SchemaError` and `jsonschema.exceptions._WrappedReferencingError` (or validate `$ref` targets via `referencing` during config validation) and surface them as `ConfigurationError`.

### 🟡 HTML report omits `assertion_results`, hiding non-blocking score drops, `src/promptguard/reporting/html_report.py:259-272`
**Problem**: Unlike the JSON and JUnit reports, the HTML template renders `att.failure_reason` (which `evaluate_assertions` sets to `None` when `passed=True`) and `item.final_response_text`, without rendering `att.assertion_results`.
**Why it matters**: When a `warning` or `info` assertion fails, the test remains `PASS` with a reduced `score` that can trigger a regression failure under `--score-drop-threshold`, yet the HTML report gives no visibility into which assertion failed.
**Suggested fix**: Render failing `att.assertion_results` details (type, severity, expected, and redacted/unredacted actual and failure reason based on `run.store_responses`) in the HTML report details column.

### 🟡 Missing test coverage for git metadata detection, `:memory:` DB, `store_responses=True` failure persistence, and unmocked CLI persistence, `tests/unit/test_storage.py`
**Problem**: Several new branches and error paths lack direct test coverage:
1. `detect_git_metadata` / `_run_git` (`src/promptguard/storage/repository.py:156-179`): happy path inside a git repo and error branches (`returncode != 0`, `OSError`/`SubprocessError`) are not unit-tested.
2. `DatabaseManager` with `Path(":memory:")` (`src/promptguard/storage/database.py:64, 77`) is untested.
3. `RunRepository.save_run` with `store_responses=True` on a `FAIL` test (`AssertionResultRow.actual` and `failure_reason` persistence) is untested in `tests/unit/test_storage.py:238-267`, and `tests/unit/test_reporting.py:365-405` never asserts on `fail_el.text` (where `_format_failure_details` formats failed `assertion_results`).
4. All tests in `tests/integration/test_persistence_reporting_cli.py` monkeypatch `SuiteRunner.run`, leaving the unmocked `FakeAdapter -> SuiteRunner -> evaluate_assertions -> RunRepository -> compare_runs -> ReportGenerator` CLI flow untested together.
**Why it matters**: Regressions in git detection, non-redacted failure reporting, or the `SuiteRunner`-to-storage seam would not be caught automatically.
**Suggested fix**: Add targeted unit tests for `detect_git_metadata`, `:memory:` DB initialization, `store_responses=True` failing assertion round-trips, and JUnit failure text, plus one unmocked `FakeAdapter` end-to-end CLI test covering persistence, regression exit code, and reports.

## Nits
- ⚪ `src/promptguard/storage/database.py:43-45`, `_migrate_v1` invokes `Base.metadata.create_all`, which will create future v2 columns prematurely on fresh `v0` databases once schema `v2` is introduced unless v1 DDL is frozen.
- ⚪ `src/promptguard/cli.py:352-411`, `run` manually calls `db_manager.dispose()` in a `try`/`finally` block instead of using `with DatabaseManager(db, create_if_missing=True) as db_manager:` like `history`, `compare`, and `report`.
- ⚪ `src/promptguard/execution/retry.py:63-74`, `RetryPolicy.evaluate` does not verify `math.isfinite(error.retry_after)` if a custom adapter constructs a transient error with `retry_after=float("nan")`.
- ⚪ `src/promptguard/reporting/comparison.py:93`, plain float subtraction (`current.average_score - baseline.average_score < -score_drop_threshold`) can exhibit IEEE 754 boundary surprises on exact drops (e.g. `0.85 - 0.90 == -0.050000000000000044 < -0.05` is `True`).

## Strengths
- Clean, strict module boundaries across `assertions/`, `execution/`, `core/`, `storage/`, and `reporting/`, verified by subprocess circular-import checks in `tests/unit/test_execution.py:379-399`.
- Robust async lifecycle in `SuiteRunner` and `TestExecutor`: rate limiters are acquired before concurrency semaphores, semaphores release before retry backoff, external `CancelledError` propagates cleanly even during `fail_fast` draining, and owned provider registries always close in `finally`.
- Solid defense-in-depth redaction and escaping: `store_responses=False` omits raw text, `actual`, and failure reasons in both SQLite (`RunRepository.save_run`) and all three report renderers, HTML templates enable Jinja2 `autoescape=True`, and JUnit XML strips invalid XML 1.0 control characters.
- Comprehensive deterministic assertion coverage in `tests/unit/test_assertions.py` (all 14 types, strict RFC 8259 JSON, non-recursive deep JSONPath traversal, strict finite float parsing, weighted scoring, and `critical` / `severity` rules).

## Test coverage
`uv run pytest -v`, `uv run ruff check .`, and `uv run pyrefly check` all pass cleanly in the current workspace (`198 passed in 53.01s`, 0 Ruff errors, 0 Pyrefly errors with 7 suppressed). Phase 3 execution controls (`tests/unit/test_execution.py`, `tests/integration/test_runner.py`) and Phase 4 deterministic assertions (`tests/unit/test_assertions.py`) have strong, deterministic test coverage without sleep-based races. Phase 5 storage, comparison, reporting, and CLI tests (`tests/unit/test_storage.py`, `tests/unit/test_reporting.py`, `tests/integration/test_persistence_reporting_cli.py`, `tests/unit/test_cli.py`) cover migrations, rollback, `store_responses=False` redaction, regression transitions (`PASS`/`FLAKY -> SKIPPED`), HTML XSS escaping, JUnit `strict_flaky`, and CLI exit codes, with the specific gaps noted under Minor above (`detect_git_metadata`, `:memory:`, `store_responses=True` failing `AssertionResultRow` round-trip, JUnit failure body assertions, and an unmocked `SuiteRunner` + reporting CLI test).
