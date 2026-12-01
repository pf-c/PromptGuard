"""Repository operations for persisting and querying PromptGuard runs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from promptguard.config import AssertionSeverity, TestSuiteConfig
from promptguard.core.models import ExecutionStatus, SuiteExecutionResult, TestExecutionResult
from promptguard.exceptions import ConfigurationError, sanitize_error_message
from promptguard.storage.database import DatabaseManager
from promptguard.storage.models import (
    AssertionResultRow,
    AttemptRow,
    RunRow,
    TestResultRow,
)

REDACTED_FAILURE_REASON = "[REDACTED: raw response storage disabled]"


@dataclass(frozen=True, slots=True)
class AssertionResultRecord:
    """Detached persisted assertion result."""

    assertion_type: str
    passed: bool
    expected: str | None
    actual: str | None
    failure_reason: str | None
    weight: float
    critical: bool
    severity: AssertionSeverity | str


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    """Detached persisted attempt record."""

    attempt_number: int
    api_attempts: int
    status: Literal["PASS", "FAIL", "ERROR"] | str
    passed: bool | None
    score: float | None
    failure_reason: str | None
    error_type: str | None
    error_message: str | None
    duration_ms: float
    input_tokens: int | None
    output_tokens: int | None
    request_id: str | None
    finish_reason: str | None
    latency_ms: float | None
    response_text: str | None
    assertion_results: tuple[AssertionResultRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class TestResultRecord:
    """Detached persisted test result record."""

    test_id: str
    provider_id: str
    provider: str
    model: str
    status: ExecutionStatus | str
    score: float | None
    duration_ms: float
    input_tokens: int | None
    output_tokens: int | None
    final_response_text: str | None
    response_sha256: str | None
    response_length: int | None
    attempts: tuple[AttemptRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class RunRecord:
    """Detached persisted suite run record."""

    id: str
    suite_name: str
    suite_hash: str
    suite_signature: str
    started_at: datetime
    finished_at: datetime
    duration_ms: float
    aborted: bool
    pass_rate: float
    average_score: float
    total_tests: int
    passed_count: int
    failed_count: int
    flaky_count: int
    error_count: int
    skipped_count: int
    total_input_tokens: int
    total_output_tokens: int
    baseline_run_id: str | None
    git_commit: str | None
    git_branch: str | None
    store_responses: bool
    test_results: tuple[TestResultRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class RunMetadata:
    """Metadata captured by the caller around a suite execution."""

    started_at: datetime
    finished_at: datetime
    suite_hash: str
    suite_signature: str
    baseline_run_id: str | None = None
    git_commit: str | None = None
    git_branch: str | None = None
    store_responses: bool = False


def compute_suite_hash(suite: TestSuiteConfig) -> str:
    """Compute a deterministic SHA256 hex digest of the canonical suite configuration."""
    payload = json.dumps(
        suite.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_suite_signature(suite: TestSuiteConfig) -> str:
    """Compute a deterministic SHA256 signature of sorted (test_id, provider_id, model) tuples."""
    provider_map = {provider.id: provider for provider in suite.providers}
    default_providers = suite.defaults.providers if suite.defaults is not None else None

    tuples: list[tuple[str, str, str]] = []
    for test in suite.tests:
        provider_ids = test.providers if test.providers is not None else (default_providers or [])
        for provider_id in provider_ids:
            provider = provider_map[provider_id]
            tuples.append((test.id, provider_id, provider.model))

    tuples.sort()
    payload = json.dumps(tuples, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def detect_git_metadata(cwd: Path | None = None) -> tuple[str | None, str | None]:
    """Return (git_commit, git_branch) if inside a git worktree, else (None, None)."""
    commit = _run_git(["rev-parse", "HEAD"], cwd=cwd)
    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
    return (commit, branch)


def _run_git(args: list[str], *, cwd: Path | None = None) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    value = completed.stdout.strip()
    return value or None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _serialize_json_value(value: object) -> str | None:
    if value is None:
        return None
    return json.dumps(value, default=str, sort_keys=True)


def _extract_test_score(item: TestExecutionResult) -> float | None:
    if item.status in ("ERROR", "SKIPPED") or not item.attempts:
        return None
    final_attempt = item.attempts[-1]
    if final_attempt.evaluation is None:
        return None
    return final_attempt.evaluation.score


def _sum_optional_tokens(values: list[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return sum(present)


def _row_to_run_record(row: RunRow, *, include_children: bool = True) -> RunRecord:
    test_records: tuple[TestResultRecord, ...] = ()
    if include_children:
        test_records = tuple(
            TestResultRecord(
                test_id=tr.test_id,
                provider_id=tr.provider_id,
                provider=tr.provider,
                model=tr.model,
                status=tr.status,
                score=tr.score,
                duration_ms=tr.duration_ms,
                input_tokens=tr.input_tokens,
                output_tokens=tr.output_tokens,
                final_response_text=tr.final_response_text,
                response_sha256=tr.response_sha256,
                response_length=tr.response_length,
                attempts=tuple(
                    AttemptRecord(
                        attempt_number=att.attempt_number,
                        api_attempts=att.api_attempts,
                        status=att.status,
                        passed=att.passed,
                        score=att.score,
                        failure_reason=att.failure_reason,
                        error_type=att.error_type,
                        error_message=att.error_message,
                        duration_ms=att.duration_ms,
                        input_tokens=att.input_tokens,
                        output_tokens=att.output_tokens,
                        request_id=att.request_id,
                        finish_reason=att.finish_reason,
                        latency_ms=att.latency_ms,
                        response_text=att.response_text,
                        assertion_results=tuple(
                            AssertionResultRecord(
                                assertion_type=ar.assertion_type,
                                passed=ar.passed,
                                expected=ar.expected,
                                actual=ar.actual,
                                failure_reason=ar.failure_reason,
                                weight=ar.weight,
                                critical=ar.critical,
                                severity=ar.severity,
                            )
                            for ar in att.assertion_results
                        ),
                    )
                    for att in tr.attempts
                ),
            )
            for tr in row.test_results
        )

    return RunRecord(
        id=row.id,
        suite_name=row.suite_name,
        suite_hash=row.suite_hash,
        suite_signature=row.suite_signature,
        started_at=_ensure_utc(row.started_at),
        finished_at=_ensure_utc(row.finished_at),
        duration_ms=row.duration_ms,
        aborted=row.aborted,
        pass_rate=row.pass_rate,
        average_score=row.average_score,
        total_tests=row.total_tests,
        passed_count=row.passed_count,
        failed_count=row.failed_count,
        flaky_count=row.flaky_count,
        error_count=row.error_count,
        skipped_count=row.skipped_count,
        total_input_tokens=row.total_input_tokens,
        total_output_tokens=row.total_output_tokens,
        baseline_run_id=row.baseline_run_id,
        git_commit=row.git_commit,
        git_branch=row.git_branch,
        store_responses=row.store_responses,
        test_results=test_records,
    )


class RunRepository:
    """Synchronous repository for persisting and querying PromptGuard suite runs."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    def save_run(
        self,
        execution_result: SuiteExecutionResult,
        metadata: RunMetadata,
    ) -> RunRecord:
        """Persist a completed SuiteExecutionResult and its child rows in one transaction."""
        run_id = str(uuid.uuid4())
        store_responses = metadata.store_responses

        passed_count = sum(1 for r in execution_result.results if r.status == "PASS")
        failed_count = sum(1 for r in execution_result.results if r.status == "FAIL")
        flaky_count = sum(1 for r in execution_result.results if r.status == "FLAKY")
        error_count = sum(1 for r in execution_result.results if r.status == "ERROR")
        skipped_count = sum(1 for r in execution_result.results if r.status == "SKIPPED")
        total_tests = len(execution_result.results)

        pass_rate = (passed_count + flaky_count) / total_tests if total_tests > 0 else 0.0

        test_rows: list[TestResultRow] = []
        scores: list[float] = []
        total_input_tokens = 0
        total_output_tokens = 0

        for item in execution_result.results:
            score = _extract_test_score(item)
            if score is not None:
                scores.append(score)

            final_text = item.final_response.text if item.final_response is not None else None
            response_sha256 = (
                hashlib.sha256(final_text.encode("utf-8")).hexdigest()
                if final_text is not None
                else None
            )
            response_length = len(final_text) if final_text is not None else None

            attempt_rows: list[AttemptRow] = []
            attempt_input_tokens: list[int | None] = []
            attempt_output_tokens: list[int | None] = []

            for att in item.attempts:
                resp = att.response
                usage = resp.usage if resp is not None else None
                att_in = usage.input_tokens if usage is not None else None
                att_out = usage.output_tokens if usage is not None else None
                attempt_input_tokens.append(att_in)
                attempt_output_tokens.append(att_out)

                eval_outcome = att.evaluation
                raw_failure = eval_outcome.failure_reason if eval_outcome is not None else None
                persisted_failure = (
                    raw_failure
                    if store_responses or raw_failure is None
                    else REDACTED_FAILURE_REASON
                )

                assertion_rows: list[AssertionResultRow] = []
                if eval_outcome is not None:
                    for ar in eval_outcome.assertion_results:
                        ar_failure = (
                            ar.failure_reason
                            if store_responses or ar.failure_reason is None
                            else REDACTED_FAILURE_REASON
                        )
                        assertion_rows.append(
                            AssertionResultRow(
                                assertion_type=ar.assertion_type,
                                passed=ar.passed,
                                expected=_serialize_json_value(ar.expected),
                                actual=(
                                    _serialize_json_value(ar.actual) if store_responses else None
                                ),
                                failure_reason=ar_failure,
                                weight=ar.weight,
                                critical=ar.critical,
                                severity=ar.severity,
                            )
                        )

                attempt_rows.append(
                    AttemptRow(
                        attempt_number=att.attempt_number,
                        api_attempts=att.api_attempts,
                        status=att.status,
                        passed=eval_outcome.passed if eval_outcome is not None else None,
                        score=eval_outcome.score if eval_outcome is not None else None,
                        failure_reason=persisted_failure,
                        error_type=att.error_type,
                        error_message=(
                            sanitize_error_message(att.error_message)
                            if att.error_message is not None
                            else None
                        ),
                        duration_ms=att.duration_ms,
                        input_tokens=att_in,
                        output_tokens=att_out,
                        request_id=resp.request_id if resp is not None else None,
                        finish_reason=resp.finish_reason if resp is not None else None,
                        latency_ms=resp.latency_ms if resp is not None else None,
                        response_text=resp.text if (resp is not None and store_responses) else None,
                        assertion_results=assertion_rows,
                    )
                )

            test_in = _sum_optional_tokens(attempt_input_tokens)
            test_out = _sum_optional_tokens(attempt_output_tokens)
            total_input_tokens += test_in or 0
            total_output_tokens += test_out or 0

            test_rows.append(
                TestResultRow(
                    test_id=item.test_id,
                    provider_id=item.provider_id,
                    provider=item.provider,
                    model=item.model,
                    status=item.status,
                    score=score,
                    duration_ms=item.duration_ms,
                    input_tokens=test_in,
                    output_tokens=test_out,
                    final_response_text=final_text if store_responses else None,
                    response_sha256=response_sha256,
                    response_length=response_length,
                    attempts=attempt_rows,
                )
            )

        average_score = sum(scores) / len(scores) if scores else 0.0

        run_row = RunRow(
            id=run_id,
            suite_name=execution_result.suite_name,
            suite_hash=metadata.suite_hash,
            suite_signature=metadata.suite_signature,
            started_at=_ensure_utc(metadata.started_at),
            finished_at=_ensure_utc(metadata.finished_at),
            duration_ms=execution_result.total_duration_ms,
            aborted=execution_result.aborted,
            pass_rate=pass_rate,
            average_score=average_score,
            total_tests=total_tests,
            passed_count=passed_count,
            failed_count=failed_count,
            flaky_count=flaky_count,
            error_count=error_count,
            skipped_count=skipped_count,
            total_input_tokens=total_input_tokens,
            total_output_tokens=total_output_tokens,
            baseline_run_id=metadata.baseline_run_id,
            git_commit=metadata.git_commit,
            git_branch=metadata.git_branch,
            store_responses=store_responses,
            test_results=test_rows,
        )

        with self._db.session() as session, session.begin():
            session.add(run_row)

        return _row_to_run_record(run_row, include_children=True)

    def get_run(self, run_id: str) -> RunRecord | None:
        """Fetch a single run by ID with all test results, attempts, and assertion results."""
        stmt = (
            select(RunRow)
            .where(RunRow.id == run_id)
            .options(
                selectinload(RunRow.test_results)
                .selectinload(TestResultRow.attempts)
                .selectinload(AttemptRow.assertion_results)
            )
        )
        with self._db.session() as session:
            row = session.execute(stmt).scalar_one_or_none()
            if row is None:
                return None
            return _row_to_run_record(row, include_children=True)

    def list_runs(
        self,
        *,
        suite_name: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RunRecord]:
        """List persisted runs ordered newest first."""
        stmt = select(RunRow).order_by(RunRow.started_at.desc(), RunRow.id.desc())
        if suite_name is not None:
            stmt = stmt.where(RunRow.suite_name == suite_name)
        stmt = stmt.limit(limit).offset(offset)

        with self._db.session() as session:
            rows = session.execute(stmt).scalars().all()
            return [_row_to_run_record(row, include_children=False) for row in rows]

    def count_runs(self, *, suite_name: str | None = None) -> int:
        """Return total number of persisted runs, optionally filtered by suite_name."""
        stmt = select(func.count()).select_from(RunRow)
        if suite_name is not None:
            stmt = stmt.where(RunRow.suite_name == suite_name)
        with self._db.session() as session:
            count = session.execute(stmt).scalar_one()
            return int(count)

    def resolve_baseline(
        self,
        *,
        suite_name: str,
        suite_signature: str,
        baseline: str = "auto",
        force: bool = False,
        exclude_run_id: str | None = None,
        before_started_at: datetime | None = None,
    ) -> RunRecord | None:
        """Resolve a baseline RunRecord for auto, explicit run_id, or none."""
        if baseline == "none":
            return None

        if baseline == "auto":
            stmt = select(RunRow).where(
                RunRow.suite_name == suite_name,
                RunRow.suite_signature == suite_signature,
                RunRow.aborted.is_(False),
            )
            if exclude_run_id is not None:
                stmt = stmt.where(RunRow.id != exclude_run_id)
            if before_started_at is not None:
                stmt = stmt.where(RunRow.started_at < before_started_at)
            stmt = (
                stmt.order_by(RunRow.started_at.desc(), RunRow.id.desc())
                .limit(1)
                .options(
                    selectinload(RunRow.test_results)
                    .selectinload(TestResultRow.attempts)
                    .selectinload(AttemptRow.assertion_results)
                )
            )
            with self._db.session() as session:
                row = session.execute(stmt).scalar_one_or_none()
                if row is None:
                    return None
                return _row_to_run_record(row, include_children=True)

        record = self.get_run(baseline)
        if record is None:
            raise ConfigurationError(f"Baseline run {baseline!r} not found.")

        if not force:
            if record.suite_name != suite_name:
                raise ConfigurationError(
                    f"Baseline run {baseline!r} is for suite {record.suite_name!r}, "
                    f"expected {suite_name!r} (pass --force-baseline to override)."
                )
            if record.suite_signature != suite_signature:
                raise ConfigurationError(
                    f"Baseline run {baseline!r} has an incompatible suite signature "
                    "(pass --force-baseline to override)."
                )

        return record
