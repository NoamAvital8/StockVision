from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from .. import db


MINIMUM_CATALOG_RECORDS = 12_000
REQUIRED_DATABASE_TABLES = frozenset(
    {
        "user",
        "watchlist",
        "stock_notification",
        "symbol_request",
        "bug_report",
        "admin_user",
        "symbol_catalog",
        "managed_symbol",
    }
)
PRIVATE_SEED_TABLES = frozenset(
    {
        "user",
        "watchlist",
        "stock_notification",
        "symbol_request",
        "bug_report",
        "admin_user",
        "account_token",
        "account_email_throttle",
    }
)


@dataclass(frozen=True)
class DatabaseHealth:
    """Describe whether the runtime database can serve website requests."""

    ready: bool
    health: str


class DatabaseInitializationError(RuntimeError):
    """Raised when runtime or seed SQLite data is missing or unsafe."""


def runtime_database_lock(
    runtime_path: str | Path,
    timeout_seconds: float = 60,
) -> FileLock:
    """Return the cross-process lock protecting SQLite bootstrap operations.

    Args:
        runtime_path: Writable SQLite path shared by application processes.
        timeout_seconds: Maximum wait for another initializer to finish.

    Returns:
        FileLock context manager stored beside the runtime database.
    """
    database_path = Path(runtime_path).expanduser().resolve()
    return FileLock(
        f"{database_path}.bootstrap.lock",
        timeout=timeout_seconds,
    )


def check_database_health() -> DatabaseHealth:
    """Probe the runtime database tables required by public stock pages.

    Args:
        None. The active Flask-SQLAlchemy session supplies the connection.

    Returns:
        Healthy readiness only when both public stock tables exist and contain
        at least one row; otherwise an unhealthy result without error details.
    """
    try:
        row = db.session.execute(
            text(
                "SELECT "
                "EXISTS(SELECT 1 FROM symbol_catalog LIMIT 1), "
                "EXISTS(SELECT 1 FROM managed_symbol LIMIT 1)"
            )
        ).one()
    except SQLAlchemyError:
        db.session.rollback()
        return DatabaseHealth(ready=False, health="unhealthy")

    ready = bool(row[0] and row[1])
    return DatabaseHealth(
        ready=ready,
        health="healthy" if ready else "unhealthy",
    )


def initialize_runtime_database(
    runtime_path: str | Path,
    seed_path: str | Path,
) -> bool:
    """Copy the immutable database seed into a missing runtime location.

    Args:
        runtime_path: Writable SQLite path used by the running application.
        seed_path: Read-only distributable database containing public seed data.

    Returns:
        ``True`` when a new runtime database was copied, otherwise ``False``.

    Raises:
        DatabaseInitializationError: If the seed or existing runtime database
            fails integrity, schema, catalog, or privacy validation.
        OSError: If the runtime directory or seed cannot be copied.
    """
    target = Path(runtime_path).expanduser().resolve()
    source = Path(seed_path).expanduser().resolve()

    if target.exists():
        validate_sqlite_database(target, require_private_tables_empty=False)
        return False

    validate_sqlite_database(source, require_private_tables_empty=True)

    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".stockvision-seed-",
        suffix=".db.tmp",
        dir=target.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as destination, source.open("rb") as origin:
            shutil.copyfileobj(origin, destination)
            destination.flush()
            os.fsync(destination.fileno())
        validate_sqlite_database(
            temporary_path,
            require_private_tables_empty=True,
        )
        os.replace(temporary_path, target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return True


def validate_sqlite_database(
    database_path: str | Path,
    *,
    require_private_tables_empty: bool,
) -> None:
    """Validate integrity, schema, catalog coverage, and optional seed privacy.

    Args:
        database_path: SQLite file that must be safe to open or distribute.
        require_private_tables_empty: Whether every user-owned table must be empty.

    Returns:
        None when all database invariants are satisfied.

    Raises:
        DatabaseInitializationError: If the file is missing, corrupt,
            incomplete, unexpectedly small, or contains private seed rows.
    """
    path = Path(database_path).expanduser().resolve()
    if not path.is_file() or path.stat().st_size == 0:
        raise DatabaseInitializationError(
            f"SQLite database is missing or empty: {path}"
        )

    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise DatabaseInitializationError(
                    f"SQLite integrity check failed for {path}."
                )
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            missing_tables = REQUIRED_DATABASE_TABLES - tables
            if missing_tables:
                raise DatabaseInitializationError(
                    "SQLite database is missing required tables: "
                    + ", ".join(sorted(missing_tables))
                )
            foreign_key_error = connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchone()
            if foreign_key_error is not None:
                raise DatabaseInitializationError(
                    f"SQLite foreign-key check failed for {path}."
                )
            catalog_count = connection.execute(
                "SELECT COUNT(*) FROM symbol_catalog"
            ).fetchone()[0]
            if catalog_count < MINIMUM_CATALOG_RECORDS:
                raise DatabaseInitializationError(
                    "SQLite symbol catalog is incomplete: "
                    f"{catalog_count} records found."
                )
            if require_private_tables_empty:
                populated = [
                    table_name
                    for table_name in sorted(PRIVATE_SEED_TABLES)
                    if table_name in tables
                    if connection.execute(
                        f'SELECT COUNT(*) FROM "{table_name}"'
                    ).fetchone()[0]
                    != 0
                ]
                if populated:
                    raise DatabaseInitializationError(
                        "Distributable seed contains private rows in: "
                        + ", ".join(populated)
                    )
        finally:
            connection.close()
    except DatabaseInitializationError:
        raise
    except sqlite3.Error as exc:
        raise DatabaseInitializationError(
            f"SQLite database could not be validated: {path}"
        ) from exc


def ensure_account_schema() -> None:
    """Upgrade the legacy SQLite account tables without losing local users.

    Args:
        None. The active Flask-SQLAlchemy engine supplies the database.

    Returns:
        None. Missing authentication columns and indexes are added in place.

    Raises:
        sqlalchemy.exc.SQLAlchemyError: If SQLite cannot apply the upgrade.

    Notes:
        Existing users are grandfathered as verified only when the
        ``email_verified_at`` column is introduced. New registrations can
        therefore remain unverified. Every legacy email-only administrator
        grant is discarded because email history cannot prove account identity;
        a verified user must be explicitly granted access with the CLI.
    """
    if db.engine.dialect.name != "sqlite":
        return

    schema = inspect(db.engine)
    user_columns = {column["name"] for column in schema.get_columns("user")}
    added_verification_column = "email_verified_at" not in user_columns

    if added_verification_column:
        db.session.execute(
            text('ALTER TABLE "user" ADD COLUMN email_verified_at DATETIME')
        )
    if "session_version" not in user_columns:
        db.session.execute(
            text(
                'ALTER TABLE "user" ADD COLUMN session_version '
                "INTEGER NOT NULL DEFAULT 0"
            )
        )
    if added_verification_column:
        db.session.execute(
            text(
                'UPDATE "user" SET email_verified_at = created_at '
                "WHERE email_verified_at IS NULL"
            )
        )

    schema = inspect(db.engine)
    admin_columns = {
        column["name"] for column in schema.get_columns("admin_user")
    }
    legacy_email_grants = "user_id" not in admin_columns
    if legacy_email_grants:
        db.session.execute(
            text(
                "ALTER TABLE admin_user ADD COLUMN user_id INTEGER "
                'REFERENCES "user"(id) ON DELETE CASCADE'
            )
        )

        db.session.execute(text("DELETE FROM admin_user"))
    else:
        db.session.execute(text("DELETE FROM admin_user WHERE user_id IS NULL"))
    db.session.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_admin_user_user_id ON admin_user(user_id)"
        )
    )
    db.session.commit()
