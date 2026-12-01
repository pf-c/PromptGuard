"""SQLite persistence."""

from promptguard.storage.database import (
    DEFAULT_DB_PATH,
    SUPPORTED_SCHEMA_VERSION,
    DatabaseManager,
    resolve_db_path,
)
from promptguard.storage.models import (
    AssertionResultRow,
    AttemptRow,
    Base,
    RunRow,
    TestResultRow,
)
from promptguard.storage.repository import (
    REDACTED_FAILURE_REASON,
    AssertionResultRecord,
    AttemptRecord,
    RunMetadata,
    RunRecord,
    RunRepository,
    TestResultRecord,
    compute_suite_hash,
    compute_suite_signature,
    detect_git_metadata,
)

__all__ = [
    "AssertionResultRecord",
    "AssertionResultRow",
    "AttemptRecord",
    "AttemptRow",
    "Base",
    "DEFAULT_DB_PATH",
    "DatabaseManager",
    "REDACTED_FAILURE_REASON",
    "RunMetadata",
    "RunRecord",
    "RunRepository",
    "RunRow",
    "SUPPORTED_SCHEMA_VERSION",
    "TestResultRecord",
    "TestResultRow",
    "compute_suite_hash",
    "compute_suite_signature",
    "detect_git_metadata",
    "resolve_db_path",
]
