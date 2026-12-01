"""SQLite database connection, PRAGMA configuration, and schema migrations."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from promptguard.exceptions import StorageError, sanitize_error_message
from promptguard.storage.models import Base

DEFAULT_DB_PATH = Path(".promptguard/promptguard.db")
SUPPORTED_SCHEMA_VERSION = 1


def resolve_db_path(db_path: Path | None = None) -> Path:
    """Resolve the SQLite database path from CLI argument, env var, or default."""
    if db_path is not None:
        return db_path
    env_path = os.environ.get("PROMPTGUARD_DB", "").strip()
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def _configure_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    """Apply required SQLite PRAGMAs on every new DBAPI connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


def _migrate_v1(connection: Connection) -> None:
    """Create initial v1 schema tables and indexes."""
    Base.metadata.create_all(bind=connection)


_MIGRATIONS: dict[int, Callable[[Connection], None]] = {
    1: _migrate_v1,
}


class DatabaseManager:
    """Manages synchronous SQLAlchemy 2.x SQLite engine, migrations, and sessions."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        create_if_missing: bool = True,
    ) -> None:
        resolved = resolve_db_path(db_path)
        self.db_path = resolved
        is_memory = str(resolved) == ":memory:"

        if not is_memory and not resolved.exists():
            if not create_if_missing:
                raise StorageError(f"Database file does not exist: {resolved}")
            try:
                resolved.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageError(
                    f"Failed to create database directory {resolved.parent}: "
                    f"{sanitize_error_message(str(exc))}"
                ) from exc

        url = "sqlite:///:memory:" if is_memory else f"sqlite:///{resolved.as_posix()}"
        try:
            self._engine: Engine = create_engine(url, future=True)
            event.listen(self._engine, "connect", _configure_sqlite_pragmas)
            self._session_factory: sessionmaker[Session] = sessionmaker(
                bind=self._engine,
                expire_on_commit=False,
                future=True,
            )
            self._run_migrations()
        except StorageError:
            self.dispose()
            raise
        except SQLAlchemyError as exc:
            self.dispose()
            raise StorageError(
                f"Failed to initialize SQLite database at {resolved}: "
                f"{sanitize_error_message(str(exc))}"
            ) from exc

    @property
    def engine(self) -> Engine:
        """Return the underlying SQLAlchemy Engine."""
        return self._engine

    def _run_migrations(self) -> None:
        """Inspect PRAGMA user_version and apply pending migrations in order."""
        with self._engine.begin() as connection:
            version_row = connection.execute(text("PRAGMA user_version")).scalar()
            current_version = int(version_row) if version_row is not None else 0

            if current_version > SUPPORTED_SCHEMA_VERSION:
                raise StorageError(
                    f"Database schema version {current_version} is newer than "
                    f"supported version {SUPPORTED_SCHEMA_VERSION}"
                )

            for target_version in range(current_version + 1, SUPPORTED_SCHEMA_VERSION + 1):
                migration_fn = _MIGRATIONS.get(target_version)
                if migration_fn is None:
                    raise StorageError(f"Missing migration handler for schema v{target_version}")
                migration_fn(connection)
                connection.execute(text(f"PRAGMA user_version = {target_version}"))

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Yield a SQLAlchemy Session and wrap database errors in StorageError."""
        session = self._session_factory()
        try:
            yield session
        except StorageError:
            session.rollback()
            raise
        except SQLAlchemyError as exc:
            session.rollback()
            raise StorageError(
                f"Database operation failed: {sanitize_error_message(str(exc))}"
            ) from exc
        finally:
            session.close()

    def dispose(self) -> None:
        """Close all pooled connections on the underlying SQLAlchemy engine."""
        if hasattr(self, "_engine"):
            self._engine.dispose()

    def __enter__(self) -> DatabaseManager:
        return self

    def __exit__(self, *args: object) -> None:
        self.dispose()
