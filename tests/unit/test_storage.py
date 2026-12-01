"""Unit tests for SQLite DatabaseManager, migrations, and RunRepository."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from promptguard.assertions.base import AssertionResult
from promptguard.config import TestSuiteConfig
from promptguard.core.models import (
    AttemptRecord as CoreAttemptRecord,
)
from promptguard.core.models import (
    EvaluationOutcome,
    SuiteExecutionResult,
    TestExecutionResult,
)
from promptguard.exceptions import ConfigurationError, StorageError
from promptguard.providers.base import NormalizedResponse, TokenUsage
from promptguard.storage import (
    DEFAULT_DB_PATH,
    REDACTED_FAILURE_REASON,
    SUPPORTED_SCHEMA_VERSION,
    DatabaseManager,
    RunMetadata,
    RunRepository,
    compute_suite_hash,
    compute_suite_signature,
    resolve_db_path,
)


def _make_suite(name: str = "test-suite", model: str = "gpt-4o-mini") -> TestSuiteConfig:
    return TestSuiteConfig.model_validate(
        {
            "version": "1",
            "name": name,
            "providers": [
                {"id": "openai-main", "provider": "openai", "model": model},
            ],
            "tests": [
                {
                    "id": "t1",
                    "prompt": "Hello",
                    "providers": ["openai-main"],
                    "assertions": [{"type": "contains", "value": "Hello"}],
                }
            ],
        }
    )


def _make_execution_result(
    *,
    suite_name: str = "test-suite",
    status: str = "PASS",
    score: float | None = 1.0,
    response_text: str = "Hello world",
    aborted: bool = False,
) -> SuiteExecutionResult:
    resp = NormalizedResponse(
        text=response_text,
        provider="openai",
        model="gpt-4o-mini",
        usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        latency_ms=42.5,
        request_id="req-123",
        finish_reason="stop",
    )
    if status == "ERROR":
        attempt = CoreAttemptRecord(
            attempt_number=1,
            api_attempts=2,
            status="ERROR",
            response=None,
            evaluation=None,
            error_type="ProviderTimeoutError",
            error_message="Request failed with Bearer sk-secretkey12345678901234567890",
            duration_ms=50.0,
        )
        test_res = TestExecutionResult(
            test_id="t1",
            provider_id="openai-main",
            provider="openai",
            model="gpt-4o-mini",
            status="ERROR",
            attempts=(attempt,),
            final_response=None,
            duration_ms=50.0,
        )
    elif status == "SKIPPED":
        test_res = TestExecutionResult(
            test_id="t1",
            provider_id="openai-main",
            provider="openai",
            model="gpt-4o-mini",
            status="SKIPPED",
            attempts=(),
            final_response=None,
            duration_ms=0.0,
        )
    else:
        passed = status in ("PASS", "FLAKY")
        ar = AssertionResult(
            assertion_type="contains",
            passed=passed,
            expected="Hello",
            actual=response_text,
            failure_reason=None if passed else f"Expected 'Hello' in {response_text!r}",
            weight=1.0,
            critical=False,
            severity="error",
        )
        outcome = EvaluationOutcome(
            passed=passed,
            score=score if score is not None else 0.0,
            failure_reason=None if passed else f"Assertion failed on {response_text!r}",
            assertion_results=(ar,),
        )
        attempt = CoreAttemptRecord(
            attempt_number=1,
            api_attempts=1,
            status="PASS" if passed else "FAIL",
            response=resp,
            evaluation=outcome,
            error_type=None,
            error_message=None,
            duration_ms=42.5,
        )
        test_res = TestExecutionResult(
            test_id="t1",
            provider_id="openai-main",
            provider="openai",
            model="gpt-4o-mini",
            status=status,  # type: ignore[arg-type]
            attempts=(attempt,),
            final_response=resp,
            duration_ms=42.5,
        )

    return SuiteExecutionResult(
        suite_name=suite_name,
        results=(test_res,),
        total_duration_ms=55.0,
        aborted=aborted,
    )


def test_resolve_db_path_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Explicit path > PROMPTGUARD_DB > default path."""
    monkeypatch.delenv("PROMPTGUARD_DB", raising=False)
    assert resolve_db_path() == DEFAULT_DB_PATH

    env_db = tmp_path / "env.db"
    monkeypatch.setenv("PROMPTGUARD_DB", str(env_db))
    assert resolve_db_path() == env_db

    explicit_db = tmp_path / "explicit.db"
    assert resolve_db_path(explicit_db) == explicit_db


def test_database_manager_pragmas_and_migration(tmp_path: Path) -> None:
    """DatabaseManager creates parent dirs, sets WAL/FK/busy_timeout, and migrates v0 -> v1."""
    db_path = tmp_path / "nested" / "promptguard.db"
    with DatabaseManager(db_path) as db, db.session() as session:
        user_version = session.execute(text("PRAGMA user_version")).scalar()
        journal_mode = session.execute(text("PRAGMA journal_mode")).scalar()
        foreign_keys = session.execute(text("PRAGMA foreign_keys")).scalar()
        busy_timeout = session.execute(text("PRAGMA busy_timeout")).scalar()
        tables = set(
            session.execute(
                text("SELECT name FROM sqlite_master WHERE type='table'")
            ).scalars().all()
        )

    assert user_version == SUPPORTED_SCHEMA_VERSION
    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1
    assert busy_timeout == 5000
    assert {"runs", "test_results", "attempts", "assertion_results"} <= tables


def test_database_manager_rejects_newer_schema_version(tmp_path: Path) -> None:
    """Opening a DB with user_version > SUPPORTED_SCHEMA_VERSION raises StorageError."""
    db_path = tmp_path / "future.db"
    with DatabaseManager(db_path) as db, db.session() as session, session.begin():
        session.execute(text(f"PRAGMA user_version = {SUPPORTED_SCHEMA_VERSION + 1}"))

    with pytest.raises(StorageError, match="newer than supported"):
        DatabaseManager(db_path)


def test_database_manager_missing_file_with_create_false(tmp_path: Path) -> None:
    """create_if_missing=False raises StorageError without creating an empty file."""
    missing = tmp_path / "missing.db"
    with pytest.raises(StorageError, match="does not exist"):
        DatabaseManager(missing, create_if_missing=False)
    assert not missing.exists()


def test_save_run_redacts_responses_by_default(tmp_path: Path) -> None:
    """store_responses=False omits raw text/actual/failure_reason but keeps sha256/length."""
    db_path = tmp_path / "redacted.db"
    suite = _make_suite()
    exec_result = _make_execution_result(status="FAIL", score=0.0, response_text="Sensitive secret")
    now = datetime.now(UTC)
    metadata = RunMetadata(
        started_at=now,
        finished_at=now + timedelta(seconds=1),
        suite_hash=compute_suite_hash(suite),
        suite_signature=compute_suite_signature(suite),
        store_responses=False,
    )

    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        saved = repo.save_run(exec_result, metadata)
        fetched = repo.get_run(saved.id)

    assert fetched is not None
    assert fetched.store_responses is False
    tr = fetched.test_results[0]
    assert tr.final_response_text is None
    assert tr.response_sha256 == hashlib.sha256(b"Sensitive secret").hexdigest()
    assert tr.response_length == len("Sensitive secret")
    att = tr.attempts[0]
    assert att.response_text is None
    assert att.failure_reason == REDACTED_FAILURE_REASON
    ar = att.assertion_results[0]
    assert ar.actual is None
    assert ar.failure_reason == REDACTED_FAILURE_REASON


def test_save_run_stores_responses_and_sanitizes_errors(tmp_path: Path) -> None:
    """store_responses=True persists raw text; error_message secrets are always sanitized."""
    db_path = tmp_path / "stored.db"
    suite = _make_suite()
    now = datetime.now(UTC)
    meta = RunMetadata(
        started_at=now,
        finished_at=now + timedelta(seconds=1),
        suite_hash=compute_suite_hash(suite),
        suite_signature=compute_suite_signature(suite),
        store_responses=True,
    )

    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        pass_run = repo.save_run(
            _make_execution_result(status="PASS", response_text="Hello stored"),
            meta,
        )
        err_run = repo.save_run(
            _make_execution_result(status="ERROR"),
            meta,
        )

    assert pass_run.test_results[0].final_response_text == "Hello stored"
    assert pass_run.test_results[0].attempts[0].response_text == "Hello stored"
    err_msg = err_run.test_results[0].attempts[0].error_message
    assert err_msg is not None
    assert "sk-secretkey" not in err_msg
    assert "[REDACTED]" in err_msg


def test_resolve_baseline_auto_explicit_and_none(tmp_path: Path) -> None:
    """Baseline resolution handles none, auto (skipping aborted/incompatible), and explicit."""
    db_path = tmp_path / "baseline.db"
    suite_a = _make_suite(name="suite-a", model="gpt-4o-mini")
    suite_b = _make_suite(name="suite-a", model="gpt-4o")
    sig_a = compute_suite_signature(suite_a)
    sig_b = compute_suite_signature(suite_b)
    now = datetime.now(UTC)

    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        assert repo.resolve_baseline(suite_name="suite-a", suite_signature=sig_a) is None

        run_a1 = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now,
                finished_at=now,
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=sig_a,
            ),
        )
        # Aborted run should be skipped by auto
        repo.save_run(
            _make_execution_result(suite_name="suite-a", aborted=True),
            RunMetadata(
                started_at=now + timedelta(seconds=10),
                finished_at=now + timedelta(seconds=11),
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=sig_a,
            ),
        )
        # Different signature run should be skipped by auto
        run_b = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now + timedelta(seconds=20),
                finished_at=now + timedelta(seconds=21),
                suite_hash=compute_suite_hash(suite_b),
                suite_signature=sig_b,
            ),
        )

        auto_res = repo.resolve_baseline(
            suite_name="suite-a",
            suite_signature=sig_a,
            baseline="auto",
        )
        assert auto_res is not None
        assert auto_res.id == run_a1.id

        assert (
            repo.resolve_baseline(suite_name="suite-a", suite_signature=sig_a, baseline="none")
            is None
        )

        with pytest.raises(ConfigurationError, match="not found"):
            repo.resolve_baseline(
                suite_name="suite-a",
                suite_signature=sig_a,
                baseline="nonexistent-id",
            )

        with pytest.raises(ConfigurationError, match="incompatible suite signature"):
            repo.resolve_baseline(
                suite_name="suite-a",
                suite_signature=sig_a,
                baseline=run_b.id,
                force=False,
            )

        forced = repo.resolve_baseline(
            suite_name="suite-a",
            suite_signature=sig_a,
            baseline=run_b.id,
            force=True,
        )
        assert forced is not None
        assert forced.id == run_b.id


def test_database_manager_error_and_session_rollback(tmp_path: Path) -> None:
    """DatabaseManager wraps init/directory/SQLAlchemy errors and rolls back failed sessions."""
    # Parent path is a regular file -> OSError on mkdir -> StorageError
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    with pytest.raises(StorageError, match="Failed to create database directory"):
        DatabaseManager(blocker / "promptguard.db")

    # Corrupt non-SQLite file -> SQLAlchemyError on migration -> StorageError
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_text("not a sqlite database", encoding="utf-8")
    with pytest.raises(StorageError, match="Failed to initialize SQLite database"):
        DatabaseManager(corrupt_db)

    # Session rollback on SQLAlchemyError and StorageError
    db_path = tmp_path / "rollback.db"
    suite = _make_suite()
    now = datetime.now(UTC)
    meta = RunMetadata(
        started_at=now,
        finished_at=now,
        suite_hash=compute_suite_hash(suite),
        suite_signature=compute_suite_signature(suite),
    )
    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        repo.save_run(_make_execution_result(), meta)
        assert repo.count_runs() == 1

        with (
            pytest.raises(StorageError, match="Database operation failed"),
            db.session() as session,
        ):
            session.execute(
                text(
                    "INSERT INTO runs (id, suite_name, suite_hash, suite_signature, "
                    "started_at, finished_at, duration_ms, aborted, pass_rate, "
                    "average_score, total_tests, passed_count, failed_count, "
                    "flaky_count, error_count, skipped_count, total_input_tokens, "
                    "total_output_tokens, store_responses) VALUES "
                    "('temp-id', 's', 'h', 'sig', '2026-01-01', '2026-01-01', "
                    "1.0, 0, 1.0, 1.0, 1, 1, 0, 0, 0, 0, 0, 0, 0)"
                )
            )
            # Trigger SQLAlchemyError before commit
            session.execute(text("SELECT * FROM nonexistent_table"))

        assert repo.count_runs() == 1

        with pytest.raises(StorageError, match="explicit abort"), db.session() as session:
            session.execute(
                text(
                    "INSERT INTO runs (id, suite_name, suite_hash, suite_signature, "
                    "started_at, finished_at, duration_ms, aborted, pass_rate, "
                    "average_score, total_tests, passed_count, failed_count, "
                    "flaky_count, error_count, skipped_count, total_input_tokens, "
                    "total_output_tokens, store_responses) VALUES "
                    "('temp-id-2', 's', 'h', 'sig', '2026-01-01', '2026-01-01', "
                    "1.0, 0, 1.0, 1.0, 1, 1, 0, 0, 0, 0, 0, 0, 0)"
                )
            )
            raise StorageError("explicit abort")

        assert repo.count_runs() == 1


def test_list_and_count_runs_suite_filtering(tmp_path: Path) -> None:
    """list_runs and count_runs filter by suite_name and order newest first."""
    db_path = tmp_path / "filter.db"
    suite_a = _make_suite(name="suite-a")
    suite_b = _make_suite(name="suite-b")
    now = datetime.now(UTC)

    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        r_a1 = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now,
                finished_at=now,
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=compute_suite_signature(suite_a),
            ),
        )
        r_b1 = repo.save_run(
            _make_execution_result(suite_name="suite-b"),
            RunMetadata(
                started_at=now + timedelta(seconds=1),
                finished_at=now + timedelta(seconds=1),
                suite_hash=compute_suite_hash(suite_b),
                suite_signature=compute_suite_signature(suite_b),
            ),
        )
        r_a2 = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now + timedelta(seconds=2),
                finished_at=now + timedelta(seconds=2),
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=compute_suite_signature(suite_a),
            ),
        )

        assert repo.count_runs() == 3
        assert repo.count_runs(suite_name="suite-a") == 2
        assert repo.count_runs(suite_name="suite-b") == 1
        assert repo.count_runs(suite_name="unknown") == 0

        a_runs = repo.list_runs(suite_name="suite-a")
        assert [r.id for r in a_runs] == [r_a2.id, r_a1.id]
        assert [r.id for r in repo.list_runs(suite_name="suite-a", limit=1, offset=1)] == [r_a1.id]
        assert [r.id for r in repo.list_runs(suite_name="suite-b")] == [r_b1.id]


def test_resolve_baseline_suite_name_mismatch_and_bounded_auto(tmp_path: Path) -> None:
    """resolve_baseline rejects mismatched suite_name unless forced and bounds auto lookup."""
    db_path = tmp_path / "suite_mismatch.db"
    suite_a = _make_suite(name="suite-a")
    suite_b = _make_suite(name="suite-b")
    sig_a = compute_suite_signature(suite_a)
    sig_b = compute_suite_signature(suite_b)
    now = datetime.now(UTC)

    with DatabaseManager(db_path) as db:
        repo = RunRepository(db)
        run_a1 = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now,
                finished_at=now,
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=sig_a,
            ),
        )
        run_a2 = repo.save_run(
            _make_execution_result(suite_name="suite-a"),
            RunMetadata(
                started_at=now + timedelta(seconds=10),
                finished_at=now + timedelta(seconds=10),
                suite_hash=compute_suite_hash(suite_a),
                suite_signature=sig_a,
            ),
        )
        run_b = repo.save_run(
            _make_execution_result(suite_name="suite-b"),
            RunMetadata(
                started_at=now + timedelta(seconds=20),
                finished_at=now + timedelta(seconds=20),
                suite_hash=compute_suite_hash(suite_b),
                suite_signature=sig_b,
            ),
        )

        with pytest.raises(ConfigurationError, match="is for suite 'suite-b', expected 'suite-a'"):
            repo.resolve_baseline(
                suite_name="suite-a",
                suite_signature=sig_a,
                baseline=run_b.id,
                force=False,
            )

        forced = repo.resolve_baseline(
            suite_name="suite-a",
            suite_signature=sig_a,
            baseline=run_b.id,
            force=True,
        )
        assert forced is not None
        assert forced.id == run_b.id

        # Bounded auto for latest run returns run_a1 (not run_a2 itself)
        prev_for_a2 = repo.resolve_baseline(
            suite_name="suite-a",
            suite_signature=sig_a,
            baseline="auto",
            exclude_run_id=run_a2.id,
            before_started_at=run_a2.started_at,
        )
        assert prev_for_a2 is not None
        assert prev_for_a2.id == run_a1.id

        # Bounded auto for oldest run returns None (not future run_a2 or run_a1 itself)
        prev_for_a1 = repo.resolve_baseline(
            suite_name="suite-a",
            suite_signature=sig_a,
            baseline="auto",
            exclude_run_id=run_a1.id,
            before_started_at=run_a1.started_at,
        )
        assert prev_for_a1 is None


def test_get_run_missing_and_save_empty_suite_results(tmp_path: Path) -> None:
    """covers: AC-2 - get_run returns None for unknown ID and save_run handles empty results."""
    suite = _make_suite()
    empty_result = SuiteExecutionResult(
        suite_name=suite.name,
        results=(),
        total_duration_ms=0.0,
        aborted=False,
    )
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    with DatabaseManager(tmp_path / "empty.db") as db:
        repo = RunRepository(db)
        assert repo.get_run("does-not-exist") is None

        saved = repo.save_run(
            empty_result,
            RunMetadata(
                started_at=now,
                finished_at=now,
                suite_hash=compute_suite_hash(suite),
                suite_signature=compute_suite_signature(suite),
            ),
        )
        assert saved.total_tests == 0
        assert saved.pass_rate == 0.0
        assert saved.average_score == 0.0
        assert saved.test_results == ()
