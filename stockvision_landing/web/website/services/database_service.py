from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
        "buy_signal_subscription",
        "stock_notification",
        "symbol_request",
        "bug_report",
        "admin_user",
        "account_token",
        "account_email_throttle",
        "push_subscription",
        "notification_event",
        "notification_delivery",
        "stock_signal_state",
        "forum_post",
        "forum_comment",
        "forum_post_like",
        "forum_comment_like",
        "forum_post_dislike",
        "forum_comment_dislike",
        "forum_discussion_creation",
        "forum_comment_creation",
        "chat_conversation",
        "chat_message",
        "chat_message_creation",
        "user_api_key",
    }
)
REQUIRED_RUNTIME_TABLES = REQUIRED_DATABASE_TABLES | frozenset(
    {
        "account_token",
        "account_email_throttle",
        "buy_signal_subscription",
        "push_subscription",
        "notification_event",
        "notification_delivery",
        "stock_signal_state",
        "forum_post",
        "forum_comment",
        "forum_post_like",
        "forum_comment_like",
        "forum_post_dislike",
        "forum_comment_dislike",
        "forum_discussion_creation",
        "forum_comment_creation",
        "chat_conversation",
        "chat_message",
        "chat_message_creation",
        "user_api_key",
    }
)
FORUM_REACTION_TABLES = {
    "forum_post_like": (
        "post_id",
        "forum_post",
        "uq_forum_post_like_user_post",
    ),
    "forum_post_dislike": (
        "post_id",
        "forum_post",
        "uq_forum_post_dislike_user_post",
    ),
    "forum_comment_like": (
        "comment_id",
        "forum_comment",
        "uq_forum_comment_like_user_comment",
    ),
    "forum_comment_dislike": (
        "comment_id",
        "forum_comment",
        "uq_forum_comment_dislike_user_comment",
    ),
}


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
        # One read-only statement is safe under concurrent SQLite test traffic
        # and avoids opening a metadata-inspection cursor for every readiness
        # request. The zero-row scalar probes still fail if any required table
        # is missing, while the first two expressions validate public data.
        schema_probes = ", ".join(
            f'(SELECT COUNT(*) FROM "{table_name}" WHERE 1 = 0) = 0'
            for table_name in sorted(
                REQUIRED_RUNTIME_TABLES - {"symbol_catalog", "managed_symbol"}
            )
        )
        row = db.session.execute(
            text(
                "SELECT "
                "EXISTS(SELECT 1 FROM symbol_catalog LIMIT 1), "
                "EXISTS(SELECT 1 FROM managed_symbol LIMIT 1), "
                + schema_probes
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


def seed_public_data_from_sqlite(seed_path: str | Path) -> bool:
    """Copy immutable public catalog data into an empty non-SQLite database.

    The packaged SQLite file remains the reproducible source artifact while
    PostgreSQL owns all runtime state. Private tables are validated as empty
    before any rows are copied, so local accounts or notifications can never
    leak into a newly initialized deployment.

    Args:
        seed_path: Packaged SQLite seed containing symbol catalog data.

    Returns:
        ``True`` when public rows were imported, otherwise ``False`` when the
        configured database was already initialized.

    Raises:
        DatabaseInitializationError: If the distributable seed is invalid.
        sqlalchemy.exc.SQLAlchemyError: If the destination insert fails.
    """
    if db.engine.dialect.name == "sqlite":
        return False

    from ..models import ManagedSymbol, SymbolCatalog

    if db.session.query(SymbolCatalog.symbol).limit(1).first() is not None:
        return False

    source = Path(seed_path).expanduser().resolve()
    validate_sqlite_database(source, require_private_tables_empty=True)
    connection = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        catalog_rows = []
        for row in connection.execute(
            "SELECT symbol, security_name, exchange, is_us_listed, "
            "is_test_issue, verification_source, last_verified_at, "
            "updated_at FROM symbol_catalog"
        ):
            record = dict(row)
            for field in ("last_verified_at", "updated_at"):
                if record[field]:
                    record[field] = datetime.fromisoformat(record[field])
            catalog_rows.append(record)
        managed_rows = []
        for row in connection.execute(
            "SELECT symbol, is_active, added_by_user_id, created_at, "
            "updated_at FROM managed_symbol"
        ):
            record = dict(row)
            for field in ("created_at", "updated_at"):
                if record[field]:
                    record[field] = datetime.fromisoformat(record[field])
            managed_rows.append(record)
    finally:
        connection.close()

    try:
        db.session.bulk_insert_mappings(SymbolCatalog, catalog_rows)
        db.session.bulk_insert_mappings(ManagedSymbol, managed_rows)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        raise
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


def ensure_notification_schema() -> None:
    """Upgrade the original price-rule table without discarding user data.

    ``create_all`` creates the current schema for fresh PostgreSQL databases,
    but it deliberately does not alter an existing SQLite table. The original
    project allowed several targets in one direction; the current invariant is
    one row per user, symbol, and direction. During an upgrade the most recent
    row in each now-conflicting group is retained and all rules default to
    email delivery.
    """

    schema = inspect(db.engine)
    if "stock_notification" not in schema.get_table_names():
        return

    columns = {column["name"] for column in schema.get_columns("stock_notification")}
    dialect = db.engine.dialect.name
    if "delivery_channel" not in columns:
        db.session.execute(
            text(
                "ALTER TABLE stock_notification ADD COLUMN delivery_channel "
                "VARCHAR(16) NOT NULL DEFAULT 'email'"
            )
        )
    if "last_observed_at" not in columns:
        timestamp_type = "DATETIME" if dialect == "sqlite" else "TIMESTAMP"
        db.session.execute(
            text(
                "ALTER TABLE stock_notification ADD COLUMN last_observed_at "
                f"{timestamp_type}"
            )
        )
    db.session.commit()

    schema = inspect(db.engine)
    unique_constraints = schema.get_unique_constraints("stock_notification")
    desired_columns = {"user_id", "stock_symbol", "condition_type"}
    has_desired_constraint = any(
        set(constraint.get("column_names") or ()) == desired_columns
        for constraint in unique_constraints
    )
    if has_desired_constraint:
        return

    if dialect == "sqlite":
        _rebuild_sqlite_stock_notification_table()
        return

    # PostgreSQL deployments created before this release can be upgraded in
    # place. Keep the newest rule in each conflicting group before replacing
    # the original four-column uniqueness constraint.
    db.session.execute(
        text(
            "DELETE FROM stock_notification AS stale "
            "USING stock_notification AS newer "
            "WHERE stale.user_id = newer.user_id "
            "AND stale.stock_symbol = newer.stock_symbol "
            "AND stale.condition_type = newer.condition_type "
            "AND stale.id < newer.id"
        )
    )
    preparer = db.engine.dialect.identifier_preparer
    for constraint in unique_constraints:
        constraint_columns = set(constraint.get("column_names") or ())
        constraint_name = constraint.get("name")
        if desired_columns.issubset(constraint_columns) and constraint_name:
            quoted_name = preparer.quote(str(constraint_name))
            db.session.execute(
                text(f"ALTER TABLE stock_notification DROP CONSTRAINT {quoted_name}")
            )
    db.session.execute(
        text(
            "ALTER TABLE stock_notification ADD CONSTRAINT "
            "uq_stock_notification_user_symbol_condition "
            "UNIQUE (user_id, stock_symbol, condition_type)"
        )
    )
    check_names = {
        constraint.get("name")
        for constraint in inspect(db.engine).get_check_constraints("stock_notification")
    }
    if "ck_stock_notification_delivery_channel" not in check_names:
        db.session.execute(
            text(
                "ALTER TABLE stock_notification ADD CONSTRAINT "
                "ck_stock_notification_delivery_channel "
                "CHECK (delivery_channel IN ('email', 'web_push'))"
            )
        )
    db.session.commit()


def _rebuild_sqlite_stock_notification_table() -> None:
    """Rebuild one legacy SQLite table around the current invariant."""

    db.session.execute(text("DROP TABLE IF EXISTS stock_notification_upgrade"))
    db.session.execute(
        text(
            """
            CREATE TABLE stock_notification_upgrade (
                id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                stock_symbol VARCHAR(16) NOT NULL,
                target_price NUMERIC(18, 4) NOT NULL,
                condition_type VARCHAR(16) NOT NULL,
                delivery_channel VARCHAR(16) NOT NULL DEFAULT 'email',
                position_status VARCHAR(16) NOT NULL DEFAULT 'no_position',
                last_observed_price NUMERIC(18, 4),
                last_observed_at DATETIME,
                triggered_at DATETIME,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                CONSTRAINT uq_stock_notification_user_symbol_condition
                    UNIQUE (user_id, stock_symbol, condition_type),
                CONSTRAINT ck_stock_notification_condition_type
                    CHECK (condition_type IN ('price_above', 'price_below')),
                CONSTRAINT ck_stock_notification_delivery_channel
                    CHECK (delivery_channel IN ('email', 'web_push')),
                CONSTRAINT ck_stock_notification_position_status
                    CHECK (position_status IN ('no_position', 'has_position')),
                CONSTRAINT ck_stock_notification_target_price_positive
                    CHECK (target_price > 0),
                CONSTRAINT ck_stock_notification_last_price_positive
                    CHECK (last_observed_price IS NULL OR last_observed_price > 0),
                CONSTRAINT ck_stock_notification_symbol_length
                    CHECK (length(trim(stock_symbol)) BETWEEN 1 AND 16),
                FOREIGN KEY(user_id) REFERENCES user (id) ON DELETE CASCADE
            )
            """
        )
    )
    db.session.execute(
        text(
            """
            INSERT INTO stock_notification_upgrade (
                id, user_id, stock_symbol, target_price, condition_type,
                delivery_channel, position_status, last_observed_price,
                last_observed_at, triggered_at, created_at, updated_at
            )
            SELECT
                id, user_id, stock_symbol, target_price, condition_type,
                CASE
                    WHEN delivery_channel IN ('email', 'web_push')
                    THEN delivery_channel ELSE 'email'
                END,
                position_status, last_observed_price, last_observed_at,
                triggered_at, created_at, updated_at
            FROM (
                SELECT stock_notification.*,
                    ROW_NUMBER() OVER (
                        PARTITION BY user_id, stock_symbol, condition_type
                        ORDER BY updated_at DESC, id DESC
                    ) AS row_rank
                FROM stock_notification
            ) AS ranked
            WHERE row_rank = 1
            """
        )
    )
    db.session.execute(text("DROP TABLE stock_notification"))
    db.session.execute(
        text(
            "ALTER TABLE stock_notification_upgrade RENAME TO stock_notification"
        )
    )
    db.session.execute(
        text(
            "CREATE INDEX ix_stock_notification_user_id "
            "ON stock_notification (user_id)"
        )
    )
    db.session.execute(
        text(
            "CREATE INDEX ix_stock_notification_stock_symbol "
            "ON stock_notification (stock_symbol)"
        )
    )
    db.session.commit()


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


def ensure_chat_schema() -> None:
    """Upgrade persisted chat tables for self-chat and expiring messages."""
    schema = inspect(db.engine)
    if "chat_conversation" not in schema.get_table_names():
        return
    conversation_columns = {
        column["name"] for column in schema.get_columns("chat_conversation")
    }
    message_columns = {
        column["name"] for column in schema.get_columns("chat_message")
    }
    if db.engine.dialect.name == "postgresql":
        if "temporary_mode" not in conversation_columns:
            db.session.execute(
                text(
                    "ALTER TABLE chat_conversation ADD COLUMN temporary_mode "
                    "BOOLEAN NOT NULL DEFAULT FALSE"
                )
            )
        if "expires_at" not in message_columns:
            db.session.execute(
                text("ALTER TABLE chat_message ADD COLUMN expires_at TIMESTAMP")
            )
        db.session.execute(
            text(
                "ALTER TABLE chat_conversation DROP CONSTRAINT IF EXISTS "
                "ck_chat_conversation_ordered_participants"
            )
        )
        db.session.execute(
            text(
                "ALTER TABLE chat_conversation ADD CONSTRAINT "
                "ck_chat_conversation_ordered_participants CHECK "
                "(participant_one_id <= participant_two_id)"
            )
        )
        db.session.execute(
            text(
                "ALTER TABLE chat_message DROP CONSTRAINT IF EXISTS "
                "ck_chat_message_distinct_participants"
            )
        )
        db.session.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_chat_message_expires_at "
                "ON chat_message(expires_at)"
            )
        )
        db.session.commit()
        return

    if db.engine.dialect.name != "sqlite":
        return
    definition = db.session.execute(
        text(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='chat_conversation'"
        )
    ).scalar() or ""
    message_definition = db.session.execute(
        text(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='chat_message'"
        )
    ).scalar() or ""
    needs_rebuild = (
        "temporary_mode" not in conversation_columns
        or "expires_at" not in message_columns
        or "participant_one_id < participant_two_id" in definition
        or "sender_id <> recipient_id" in message_definition
    )
    if not needs_rebuild:
        return
    db.session.remove()
    connection = db.engine.raw_connection()
    try:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.executescript(
            """
            BEGIN;
            CREATE TABLE chat_conversation_upgrade (
                id INTEGER NOT NULL PRIMARY KEY,
                participant_one_id INTEGER NOT NULL,
                participant_two_id INTEGER NOT NULL,
                created_at DATETIME NOT NULL,
                last_message_at DATETIME NOT NULL,
                temporary_mode BOOLEAN NOT NULL DEFAULT 0,
                CONSTRAINT uq_chat_conversation_participants UNIQUE
                    (participant_one_id, participant_two_id),
                CONSTRAINT ck_chat_conversation_ordered_participants CHECK
                    (participant_one_id <= participant_two_id),
                FOREIGN KEY(participant_one_id) REFERENCES user(id) ON DELETE CASCADE,
                FOREIGN KEY(participant_two_id) REFERENCES user(id) ON DELETE CASCADE
            );
            INSERT INTO chat_conversation_upgrade
                (id, participant_one_id, participant_two_id, created_at,
                 last_message_at, temporary_mode)
            SELECT id, participant_one_id, participant_two_id, created_at,
                   last_message_at, 0
            FROM chat_conversation;
            DROP TABLE chat_conversation;
            ALTER TABLE chat_conversation_upgrade RENAME TO chat_conversation;
            CREATE INDEX ix_chat_conversation_participant_one_id
                ON chat_conversation(participant_one_id);
            CREATE INDEX ix_chat_conversation_participant_two_id
                ON chat_conversation(participant_two_id);
            CREATE INDEX ix_chat_conversation_last_message_at
                ON chat_conversation(last_message_at);
            CREATE INDEX ix_chat_conversation_last_message
                ON chat_conversation(last_message_at, id);

            CREATE TABLE chat_message_upgrade (
                id INTEGER NOT NULL PRIMARY KEY,
                conversation_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                recipient_id INTEGER NOT NULL,
                client_token VARCHAR(36) NOT NULL,
                body TEXT NOT NULL,
                image_filename VARCHAR(80),
                video_filename VARCHAR(80),
                created_at DATETIME NOT NULL,
                expires_at DATETIME,
                read_at DATETIME,
                CONSTRAINT ck_chat_message_body_length CHECK
                    (length(trim(body)) BETWEEN 1 AND 2000),
                CONSTRAINT ck_chat_message_single_media CHECK
                    (image_filename IS NULL OR video_filename IS NULL),
                CONSTRAINT ck_chat_message_client_token_length CHECK
                    (length(client_token) = 36),
                CONSTRAINT uq_chat_message_sender_client_token UNIQUE
                    (sender_id, client_token),
                FOREIGN KEY(conversation_id) REFERENCES chat_conversation(id)
                    ON DELETE CASCADE,
                FOREIGN KEY(sender_id) REFERENCES user(id) ON DELETE CASCADE,
                FOREIGN KEY(recipient_id) REFERENCES user(id) ON DELETE CASCADE
            );
            INSERT INTO chat_message_upgrade
                (id, conversation_id, sender_id, recipient_id, client_token,
                 body, image_filename, video_filename, created_at, expires_at,
                 read_at)
            SELECT id, conversation_id, sender_id, recipient_id, client_token,
                   body, image_filename, video_filename, created_at, NULL,
                   read_at
            FROM chat_message;
            DROP TABLE chat_message;
            ALTER TABLE chat_message_upgrade RENAME TO chat_message;
            CREATE INDEX ix_chat_message_conversation_id
                ON chat_message(conversation_id);
            CREATE INDEX ix_chat_message_sender_id ON chat_message(sender_id);
            CREATE INDEX ix_chat_message_recipient_id ON chat_message(recipient_id);
            CREATE INDEX ix_chat_message_created_at ON chat_message(created_at);
            CREATE INDEX ix_chat_message_expires_at ON chat_message(expires_at);
            CREATE INDEX ix_chat_message_read_at ON chat_message(read_at);
            CREATE INDEX ix_chat_message_image_filename ON chat_message(image_filename);
            CREATE INDEX ix_chat_message_video_filename ON chat_message(video_filename);
            CREATE INDEX ix_chat_message_conversation_id_id
                ON chat_message(conversation_id, id);
            CREATE INDEX ix_chat_message_recipient_unread
                ON chat_message(recipient_id, read_at, id);
            COMMIT;
            """
        )
        cursor.execute("PRAGMA foreign_keys=ON")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def ensure_forum_schema() -> None:
    """Upgrade forum retention and backfill durable anti-spam quota ledgers.

    ``create_all`` creates the two quota-ledger tables on a fresh or existing
    deployment but does not populate them for discussions and comments that
    predate the quota feature. This migration records discussions from the
    active 24-hour window and every surviving comment. Unique source-ID
    indexes plus dialect-appropriate conflict-ignore inserts make concurrent
    or repeated startup calls idempotent on both SQLite and PostgreSQL. Legacy
    forum author keys are also changed from required cascade-delete ownership
    to nullable ``ON DELETE SET NULL`` links so account deletion anonymizes
    contributions instead of erasing community history. Reaction rows receive
    surrogate primary keys and nullable delete-to-null user links for the same
    reason, while a separate unique pair still limits every active user to one
    reaction of each kind per target.

    :return: Nothing.
    """
    schema = inspect(db.engine)
    table_names = set(schema.get_table_names())
    if "forum_post" not in table_names:
        return
    columns = {column["name"] for column in schema.get_columns("forum_post")}
    if "image_filename" not in columns:
        db.session.execute(
            text("ALTER TABLE forum_post ADD COLUMN image_filename VARCHAR(80)")
        )
        db.session.commit()
    if "video_filename" not in columns:
        db.session.execute(
            text("ALTER TABLE forum_post ADD COLUMN video_filename VARCHAR(80)")
        )
        db.session.commit()
    db.session.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_forum_post_image_filename "
            "ON forum_post(image_filename)"
        )
    )
    db.session.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_forum_post_video_filename "
            "ON forum_post(video_filename)"
        )
    )
    db.session.commit()
    comment_columns = {
        column["name"] for column in schema.get_columns("forum_comment")
    }
    if "image_filename" not in comment_columns:
        db.session.execute(
            text("ALTER TABLE forum_comment ADD COLUMN image_filename VARCHAR(80)")
        )
        db.session.commit()
    if "video_filename" not in comment_columns:
        db.session.execute(
            text("ALTER TABLE forum_comment ADD COLUMN video_filename VARCHAR(80)")
        )
        db.session.commit()
    db.session.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_forum_comment_image_filename "
            "ON forum_comment(image_filename)"
        )
    )
    db.session.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_forum_comment_video_filename "
            "ON forum_comment(video_filename)"
        )
    )
    db.session.commit()
    _ensure_forum_single_media_invariant()

    schema = inspect(db.engine)
    if _forum_author_links_require_upgrade(schema):
        dialect = db.engine.dialect.name
        if dialect == "sqlite":
            _rebuild_sqlite_forum_author_links()
        elif dialect == "postgresql":
            _upgrade_postgresql_forum_author_links(schema)
        else:
            raise DatabaseInitializationError(
                "Forum account-retention migration supports SQLite and PostgreSQL."
            )

    schema = inspect(db.engine)
    reaction_tables_to_upgrade = [
        table_name
        for table_name, (target_column, _, _) in FORUM_REACTION_TABLES.items()
        if _forum_reaction_table_requires_upgrade(
            schema,
            table_name,
            target_column,
        )
    ]
    if reaction_tables_to_upgrade:
        dialect = db.engine.dialect.name
        if dialect == "sqlite":
            _rebuild_sqlite_forum_reactions(reaction_tables_to_upgrade)
        elif dialect == "postgresql":
            _upgrade_postgresql_forum_reactions(
                schema,
                reaction_tables_to_upgrade,
            )
        else:
            raise DatabaseInitializationError(
                "Forum reaction-retention migration supports SQLite and PostgreSQL."
            )

    ledger_tables = {
        "forum_discussion_creation",
        "forum_comment_creation",
    }
    if not ledger_tables <= table_names:
        # This can only occur when create_all was intentionally skipped by an
        # external migration runner. Avoid issuing partial backfill SQL against
        # a schema that does not yet contain both current model tables.
        db.session.commit()
        return

    discussion_cutoff = datetime.now(timezone.utc).replace(
        tzinfo=None
    ) - timedelta(hours=24)
    insert_prefix = (
        "INSERT OR IGNORE INTO"
        if db.engine.dialect.name == "sqlite"
        else "INSERT INTO"
    )
    conflict_suffix = (
        "" if db.engine.dialect.name == "sqlite" else " ON CONFLICT(post_id) DO NOTHING"
    )
    db.session.execute(
        text(
            f"{insert_prefix} forum_discussion_creation "
            "(user_id, post_id, created_at) "
            "SELECT post.author_id, post.id, post.created_at "
            "FROM forum_post AS post "
            "WHERE post.author_id IS NOT NULL "
            "AND post.created_at >= :discussion_cutoff "
            f"{conflict_suffix}"
        ),
        {"discussion_cutoff": discussion_cutoff},
    )
    conflict_suffix = (
        "" if db.engine.dialect.name == "sqlite" else " ON CONFLICT(comment_id) DO NOTHING"
    )
    db.session.execute(
        text(
            f"{insert_prefix} forum_comment_creation "
            "(user_id, post_id, comment_id, created_at) "
            "SELECT comment.author_id, comment.post_id, comment.id, "
            "comment.created_at "
            "FROM forum_comment AS comment "
            "WHERE comment.author_id IS NOT NULL "
            f"{conflict_suffix}"
        )
    )
    db.session.commit()


def _forum_author_links_require_upgrade(schema: object) -> bool:
    """Return whether forum content still cascades with account deletion.

    :param schema: SQLAlchemy inspector for the active runtime database.
    :return: ``True`` when either author column is non-nullable or does not use
        the required ``ON DELETE SET NULL`` foreign-key action.
    """
    for table_name in ("forum_post", "forum_comment"):
        columns = {
            column["name"]: column
            for column in schema.get_columns(table_name)
        }
        author_column = columns.get("author_id")
        if author_column is None or not bool(author_column.get("nullable")):
            return True
        matching_foreign_key = False
        for foreign_key in schema.get_foreign_keys(table_name):
            if (
                tuple(foreign_key.get("constrained_columns") or ())
                != ("author_id",)
                or foreign_key.get("referred_table") != "user"
            ):
                continue
            matching_foreign_key = True
            on_delete = str(
                (foreign_key.get("options") or {}).get("ondelete") or ""
            ).upper()
            if on_delete != "SET NULL":
                return True
        if not matching_foreign_key:
            return True
    return False


def _upgrade_postgresql_forum_author_links(schema: object) -> None:
    """Make PostgreSQL forum authors nullable with delete-to-null behavior.

    :param schema: SQLAlchemy inspector captured before the schema mutation.
    :return: Nothing after both ownership keys are replaced transactionally.
    :raises sqlalchemy.exc.SQLAlchemyError: If PostgreSQL rejects the migration.
    """
    preparer = db.engine.dialect.identifier_preparer
    for table_name in ("forum_post", "forum_comment"):
        for foreign_key in schema.get_foreign_keys(table_name):
            if (
                tuple(foreign_key.get("constrained_columns") or ())
                != ("author_id",)
                or foreign_key.get("referred_table") != "user"
            ):
                continue
            constraint_name = foreign_key.get("name")
            if constraint_name:
                db.session.execute(
                    text(
                        f"ALTER TABLE {preparer.quote(table_name)} "
                        "DROP CONSTRAINT "
                        f"{preparer.quote(str(constraint_name))}"
                    )
                )
        db.session.execute(
            text(
                f"ALTER TABLE {preparer.quote(table_name)} "
                "ALTER COLUMN author_id DROP NOT NULL"
            )
        )
        db.session.execute(
            text(
                f"ALTER TABLE {preparer.quote(table_name)} ADD CONSTRAINT "
                f"fk_{table_name}_author_id_user FOREIGN KEY (author_id) "
                'REFERENCES "user" (id) ON DELETE SET NULL'
            )
        )
    db.session.commit()


def _rebuild_sqlite_forum_author_links() -> None:
    """Rebuild SQLite forum content without losing posts, comments, or images.

    SQLite cannot alter a column's nullability or foreign-key delete action in
    place. The two content tables are therefore copied and atomically replaced
    while foreign-key enforcement is temporarily disabled. A full foreign-key
    check runs before commit, and any failure rolls the replacement back.

    :return: Nothing after both tables and their indexes are safely replaced.
    :raises DatabaseInitializationError: If rebuilt rows violate any declared
        foreign key.
    :raises sqlite3.Error: If SQLite rejects the transactional rebuild.
    """
    db.session.commit()
    db.session.remove()
    connection = db.engine.raw_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        cursor.execute("DROP TABLE IF EXISTS forum_post_author_upgrade")
        cursor.execute("DROP TABLE IF EXISTS forum_comment_author_upgrade")
        cursor.execute(
            """
            CREATE TABLE forum_post_author_upgrade (
                id INTEGER NOT NULL,
                author_id INTEGER,
                subject VARCHAR(160) NOT NULL,
                body TEXT NOT NULL,
                image_filename VARCHAR(80),
                video_filename VARCHAR(80),
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                CONSTRAINT ck_forum_post_subject_length CHECK (
                    length(trim(subject)) BETWEEN 3 AND 160
                ),
                CONSTRAINT ck_forum_post_body_length CHECK (
                    length(trim(body)) BETWEEN 1 AND 10000
                ),
                CONSTRAINT ck_forum_post_single_media CHECK (
                    image_filename IS NULL OR video_filename IS NULL
                ),
                FOREIGN KEY(author_id) REFERENCES user (id) ON DELETE SET NULL
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO forum_post_author_upgrade (
                id, author_id, subject, body, image_filename, video_filename,
                created_at, updated_at
            )
            SELECT
                id, author_id, subject, body, image_filename, video_filename,
                created_at, updated_at
            FROM forum_post
            """
        )
        cursor.execute(
            """
            CREATE TABLE forum_comment_author_upgrade (
                id INTEGER NOT NULL,
                post_id INTEGER NOT NULL,
                author_id INTEGER,
                parent_comment_id INTEGER,
                body TEXT NOT NULL,
                image_filename VARCHAR(80),
                video_filename VARCHAR(80),
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                PRIMARY KEY (id),
                CONSTRAINT ck_forum_comment_body_length CHECK (
                    length(trim(body)) BETWEEN 1 AND 5000
                ),
                CONSTRAINT ck_forum_comment_not_own_parent CHECK (
                    parent_comment_id IS NULL OR parent_comment_id <> id
                ),
                CONSTRAINT ck_forum_comment_single_media CHECK (
                    image_filename IS NULL OR video_filename IS NULL
                ),
                FOREIGN KEY(post_id) REFERENCES forum_post (id) ON DELETE CASCADE,
                FOREIGN KEY(author_id) REFERENCES user (id) ON DELETE SET NULL,
                FOREIGN KEY(parent_comment_id)
                    REFERENCES forum_comment_author_upgrade (id) ON DELETE SET NULL
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO forum_comment_author_upgrade (
                id, post_id, author_id, parent_comment_id, body,
                image_filename, video_filename, created_at, updated_at
            )
            SELECT
                id, post_id, author_id, parent_comment_id, body,
                image_filename, video_filename, created_at, updated_at
            FROM forum_comment
            """
        )
        cursor.execute("DROP TABLE forum_comment")
        cursor.execute("DROP TABLE forum_post")
        cursor.execute(
            "ALTER TABLE forum_post_author_upgrade RENAME TO forum_post"
        )
        cursor.execute(
            "ALTER TABLE forum_comment_author_upgrade RENAME TO forum_comment"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_post_author_id ON forum_post(author_id)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_post_created_at ON forum_post(created_at)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_post_image_filename "
            "ON forum_post(image_filename)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_post_video_filename "
            "ON forum_post(video_filename)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_author_id ON forum_comment(author_id)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_post_id ON forum_comment(post_id)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_parent_comment_id "
            "ON forum_comment(parent_comment_id)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_created_at ON forum_comment(created_at)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_image_filename "
            "ON forum_comment(image_filename)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_video_filename "
            "ON forum_comment(video_filename)"
        )
        cursor.execute(
            "CREATE INDEX ix_forum_comment_post_parent_created "
            "ON forum_comment(post_id, parent_comment_id, created_at)"
        )
        violation = cursor.execute("PRAGMA foreign_key_check").fetchone()
        if violation is not None:
            raise DatabaseInitializationError(
                "SQLite forum ownership migration failed its foreign-key check."
            )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()
            connection.close()


def _forum_reaction_table_requires_upgrade(
    schema: object,
    table_name: str,
    target_column: str,
) -> bool:
    """Return whether one reaction table would lose rows with its user.

    :param schema: SQLAlchemy inspector for the active runtime database.
    :param table_name: One trusted reaction table from
        :data:`FORUM_REACTION_TABLES`.
    :param target_column: ``post_id`` or ``comment_id`` for that table.
    :return: ``True`` unless the surrogate primary key, nullable user link,
        delete-to-null action, and active-user unique pair are all present.
    """
    if table_name not in set(schema.get_table_names()):
        return False
    columns = {
        column["name"]: column for column in schema.get_columns(table_name)
    }
    user_column = columns.get("user_id")
    if "id" not in columns or user_column is None or not bool(
        user_column.get("nullable")
    ):
        return True

    primary_key = schema.get_pk_constraint(table_name)
    if tuple(primary_key.get("constrained_columns") or ()) != ("id",):
        return True

    user_key_is_retained = False
    for foreign_key in schema.get_foreign_keys(table_name):
        if (
            tuple(foreign_key.get("constrained_columns") or ())
            != ("user_id",)
            or foreign_key.get("referred_table") != "user"
        ):
            continue
        on_delete = str(
            (foreign_key.get("options") or {}).get("ondelete") or ""
        ).upper()
        user_key_is_retained = on_delete == "SET NULL"
        break
    if not user_key_is_retained:
        return True

    required_pair = {"user_id", target_column}
    unique_pairs = {
        frozenset(constraint.get("column_names") or ())
        for constraint in schema.get_unique_constraints(table_name)
    }
    unique_pairs.update(
        frozenset(index.get("column_names") or ())
        for index in schema.get_indexes(table_name)
        if bool(index.get("unique"))
    )
    return frozenset(required_pair) not in unique_pairs


def _upgrade_postgresql_forum_reactions(
    schema: object,
    table_names: list[str],
) -> None:
    """Upgrade legacy PostgreSQL reactions without dropping their rows.

    PostgreSQL DDL is transactional. Each old two-column primary key is
    replaced with a generated integer identity, the former key becomes a
    unique active-user pair, and deleting a user anonymizes rather than
    cascades the reaction.

    :param schema: Inspector captured before this atomic schema mutation.
    :param table_names: Trusted reaction tables requiring an upgrade.
    :return: Nothing after all requested tables commit together.
    """
    preparer = db.engine.dialect.identifier_preparer
    for table_name in table_names:
        target_column, _, unique_name = FORUM_REACTION_TABLES[table_name]
        quoted_table = preparer.quote(table_name)
        columns = {
            column["name"]: column
            for column in schema.get_columns(table_name)
        }
        if "id" not in columns:
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} "
                    "ADD COLUMN id SERIAL NOT NULL"
                )
            )

        primary_key = schema.get_pk_constraint(table_name)
        primary_columns = tuple(
            primary_key.get("constrained_columns") or ()
        )
        if primary_columns != ("id",):
            primary_name = primary_key.get("name")
            if not primary_name:
                raise DatabaseInitializationError(
                    f"Could not identify the primary key for {table_name}."
                )
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} DROP CONSTRAINT "
                    f"{preparer.quote(str(primary_name))}"
                )
            )
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} ADD CONSTRAINT "
                    f"{preparer.quote(f'{table_name}_pkey')} PRIMARY KEY (id)"
                )
            )

        matching_user_keys = [
            foreign_key
            for foreign_key in schema.get_foreign_keys(table_name)
            if tuple(foreign_key.get("constrained_columns") or ())
            == ("user_id",)
            and foreign_key.get("referred_table") == "user"
        ]
        user_key_is_retained = any(
            str(
                (foreign_key.get("options") or {}).get("ondelete") or ""
            ).upper()
            == "SET NULL"
            for foreign_key in matching_user_keys
        )
        if not bool(columns["user_id"].get("nullable")):
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} "
                    "ALTER COLUMN user_id DROP NOT NULL"
                )
            )
        if not user_key_is_retained:
            for foreign_key in matching_user_keys:
                constraint_name = foreign_key.get("name")
                if not constraint_name:
                    raise DatabaseInitializationError(
                        f"Could not identify the user key for {table_name}."
                    )
                db.session.execute(
                    text(
                        f"ALTER TABLE {quoted_table} DROP CONSTRAINT "
                        f"{preparer.quote(str(constraint_name))}"
                    )
                )
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} ADD CONSTRAINT "
                    f"{preparer.quote(f'fk_{table_name}_user_id_user')} "
                    'FOREIGN KEY (user_id) REFERENCES "user" (id) '
                    "ON DELETE SET NULL"
                )
            )

        required_pair = frozenset({"user_id", target_column})
        unique_pairs = {
            frozenset(constraint.get("column_names") or ())
            for constraint in schema.get_unique_constraints(table_name)
        }
        unique_pairs.update(
            frozenset(index.get("column_names") or ())
            for index in schema.get_indexes(table_name)
            if bool(index.get("unique"))
        )
        if required_pair not in unique_pairs:
            db.session.execute(
                text(
                    f"ALTER TABLE {quoted_table} ADD CONSTRAINT "
                    f"{preparer.quote(unique_name)} UNIQUE "
                    f"(user_id, {preparer.quote(target_column)})"
                )
            )

        db.session.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS "
                f"{preparer.quote(f'ix_{table_name}_user_id')} "
                f"ON {quoted_table} (user_id)"
            )
        )
        db.session.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS "
                f"{preparer.quote(f'ix_{table_name}_{target_column}')} "
                f"ON {quoted_table} ({preparer.quote(target_column)})"
            )
        )
    db.session.commit()


def _ensure_forum_single_media_invariant() -> None:
    """Enforce one image-or-video attachment on posts and comments.

    Fresh tables receive the model CHECK constraint. PostgreSQL deployments
    upgraded in place receive the same named constraint. SQLite cannot add a
    CHECK without rebuilding a referenced table, so idempotent insert/update
    triggers enforce the identical condition for already-current schemas.

    :return: Nothing after the dialect-specific guard is present.
    """
    dialect = db.engine.dialect.name
    if dialect == "postgresql":
        for table_name in ("forum_post", "forum_comment"):
            constraint_name = f"ck_{table_name}_single_media"
            db.session.execute(
                text(
                    f"""
                DO $stockvision$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1
                        FROM pg_constraint
                        WHERE conname = '{constraint_name}'
                          AND conrelid = '{table_name}'::regclass
                    ) THEN
                        ALTER TABLE {table_name}
                        ADD CONSTRAINT {constraint_name}
                        CHECK (
                            image_filename IS NULL OR video_filename IS NULL
                        );
                    END IF;
                END
                $stockvision$
                """
                )
            )
    elif dialect == "sqlite":
        for table_name in ("forum_post", "forum_comment"):
            db.session.execute(
                text(
                    f"""
                CREATE TRIGGER IF NOT EXISTS ck_{table_name}_single_media_insert
                BEFORE INSERT ON {table_name}
                WHEN NEW.image_filename IS NOT NULL
                 AND NEW.video_filename IS NOT NULL
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        '{table_name} permits only one media attachment'
                    );
                END
                """
                )
            )
            db.session.execute(
                text(
                    f"""
                CREATE TRIGGER IF NOT EXISTS ck_{table_name}_single_media_update
                BEFORE UPDATE OF image_filename, video_filename ON {table_name}
                WHEN NEW.image_filename IS NOT NULL
                 AND NEW.video_filename IS NOT NULL
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        '{table_name} permits only one media attachment'
                    );
                END
                """
                )
            )
    db.session.commit()


def _rebuild_sqlite_forum_reactions(table_names: list[str]) -> None:
    """Rebuild legacy SQLite reactions with anonymizing user ownership.

    Reaction IDs are not referenced externally, so legacy rows without an ID
    can receive deterministic SQLite row IDs during the copy. Existing IDs are
    retained when rerunning after an incomplete historic migration. All four
    possible tables are replaced in one transaction and verified before commit.

    :param table_names: Trusted reaction tables requiring an upgrade.
    :return: Nothing after preserved rows pass SQLite's foreign-key check.
    """
    db.session.commit()
    db.session.remove()
    connection = db.engine.raw_connection()
    cursor = connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        for table_name in table_names:
            target_column, target_table, unique_name = FORUM_REACTION_TABLES[
                table_name
            ]
            upgrade_table = f"{table_name}_retention_upgrade"
            cursor.execute(f'DROP TABLE IF EXISTS "{upgrade_table}"')
            cursor.execute(
                f'''
                CREATE TABLE "{upgrade_table}" (
                    id INTEGER NOT NULL,
                    user_id INTEGER,
                    {target_column} INTEGER NOT NULL,
                    created_at DATETIME NOT NULL,
                    PRIMARY KEY (id),
                    CONSTRAINT {unique_name}
                        UNIQUE (user_id, {target_column}),
                    FOREIGN KEY(user_id)
                        REFERENCES user (id) ON DELETE SET NULL,
                    FOREIGN KEY({target_column})
                        REFERENCES {target_table} (id) ON DELETE CASCADE
                )
                '''
            )
            legacy_columns = {
                row[1]
                for row in cursor.execute(
                    f'PRAGMA table_info("{table_name}")'
                ).fetchall()
            }
            if "id" in legacy_columns:
                cursor.execute(
                    f'''
                    INSERT INTO "{upgrade_table}" (
                        id, user_id, {target_column}, created_at
                    )
                    SELECT id, user_id, {target_column}, created_at
                    FROM "{table_name}"
                    '''
                )
            else:
                cursor.execute(
                    f'''
                    INSERT INTO "{upgrade_table}" (
                        user_id, {target_column}, created_at
                    )
                    SELECT user_id, {target_column}, created_at
                    FROM "{table_name}"
                    '''
                )
            cursor.execute(f'DROP TABLE "{table_name}"')
            cursor.execute(
                f'ALTER TABLE "{upgrade_table}" RENAME TO "{table_name}"'
            )
            cursor.execute(
                f'CREATE INDEX "ix_{table_name}_user_id" '
                f'ON "{table_name}" (user_id)'
            )
            cursor.execute(
                f'CREATE INDEX "ix_{table_name}_{target_column}" '
                f'ON "{table_name}" ({target_column})'
            )

        violation = cursor.execute("PRAGMA foreign_key_check").fetchone()
        if violation is not None:
            raise DatabaseInitializationError(
                "SQLite forum reaction migration failed its foreign-key check."
            )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()
            connection.close()


def ensure_bug_report_schema() -> None:
    """Upgrade existing bug-report records with resolution tracking.

    ``db.create_all`` creates the complete table on a fresh installation but
    cannot add columns or keys to a table from an older release. This migration
    preserves every report, adds nullable fixed/closed/note fields, and
    enforces the requested natural key of user ID plus opening timestamp.

    :return: Nothing. The active database schema is upgraded in place.
    :raises sqlalchemy.exc.SQLAlchemyError: If the database rejects the
        non-destructive schema update.
    """
    schema = inspect(db.engine)
    if "bug_report" not in schema.get_table_names():
        return

    columns = {column["name"] for column in schema.get_columns("bug_report")}
    dialect = db.engine.dialect.name
    if "fixed" not in columns:
        boolean_type = "BOOLEAN" if dialect != "sqlite" else "BOOLEAN"
        db.session.execute(
            text(f"ALTER TABLE bug_report ADD COLUMN fixed {boolean_type}")
        )
    if "closed_at" not in columns:
        timestamp_type = "DATETIME" if dialect == "sqlite" else "TIMESTAMP"
        db.session.execute(
            text(
                "ALTER TABLE bug_report ADD COLUMN closed_at "
                f"{timestamp_type}"
            )
        )
    if "resolution_note" not in columns:
        db.session.execute(
            text("ALTER TABLE bug_report ADD COLUMN resolution_note TEXT")
        )
    db.session.commit()

    schema = inspect(db.engine)
    if _bug_report_user_link_requires_upgrade(schema):
        if dialect == "sqlite":
            _rebuild_sqlite_bug_report_table()
        elif dialect == "postgresql":
            _upgrade_postgresql_bug_report_user_link(schema)
        else:
            raise DatabaseInitializationError(
                "Bug-report account deletion migration supports SQLite and PostgreSQL."
            )

    db.session.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_bug_report_user_created_at "
            "ON bug_report(user_id, created_at)"
        )
    )
    db.session.commit()


def _bug_report_user_link_requires_upgrade(schema: object) -> bool:
    """Return whether support rows cannot yet survive account deletion.

    :param schema: SQLAlchemy inspector for the active runtime database.
    :return: ``True`` when ``user_id`` is non-null or lacks ``ON DELETE SET NULL``.
    """
    columns = {
        column["name"]: column
        for column in schema.get_columns("bug_report")
    }
    user_column = columns.get("user_id")
    if user_column is None or not bool(user_column.get("nullable")):
        return True
    for foreign_key in schema.get_foreign_keys("bug_report"):
        if (
            tuple(foreign_key.get("constrained_columns") or ()) == ("user_id",)
            and foreign_key.get("referred_table") == "user"
        ):
            on_delete = str(
                (foreign_key.get("options") or {}).get("ondelete") or ""
            ).upper()
            return on_delete != "SET NULL"
    return True


def _upgrade_postgresql_bug_report_user_link(schema: object) -> None:
    """Make PostgreSQL support ownership nullable with delete-to-null behavior.

    :param schema: SQLAlchemy inspector captured before the schema mutation.
    :return: Nothing after replacing the ownership foreign key transactionally.
    :raises sqlalchemy.exc.SQLAlchemyError: If PostgreSQL rejects the migration.
    """
    preparer = db.engine.dialect.identifier_preparer
    for foreign_key in schema.get_foreign_keys("bug_report"):
        if (
            tuple(foreign_key.get("constrained_columns") or ()) != ("user_id",)
            or foreign_key.get("referred_table") != "user"
        ):
            continue
        constraint_name = foreign_key.get("name")
        if constraint_name:
            db.session.execute(
                text(
                    "ALTER TABLE bug_report DROP CONSTRAINT "
                    f"{preparer.quote(str(constraint_name))}"
                )
            )
    db.session.execute(
        text("ALTER TABLE bug_report ALTER COLUMN user_id DROP NOT NULL")
    )
    db.session.execute(
        text(
            "ALTER TABLE bug_report ADD CONSTRAINT "
            "fk_bug_report_user_id_user FOREIGN KEY (user_id) "
            'REFERENCES "user" (id) ON DELETE SET NULL'
        )
    )
    db.session.commit()


def _rebuild_sqlite_bug_report_table() -> None:
    """Rebuild SQLite support storage while preserving every report record.

    Existing valid resolution state is copied unchanged. Invalid legacy partial
    state is normalized back to an open request so the current check constraint
    cannot turn a startup migration into data loss.

    :return: Nothing after the replacement table and indexes are committed.
    :raises sqlalchemy.exc.SQLAlchemyError: If SQLite rejects the rebuild.
    """
    db.session.execute(text("DROP TABLE IF EXISTS bug_report_upgrade"))
    db.session.execute(
        text(
            """
            CREATE TABLE bug_report_upgrade (
                id INTEGER NOT NULL,
                user_id INTEGER,
                idempotency_key VARCHAR(64) NOT NULL,
                description TEXT NOT NULL,
                page_url VARCHAR(2048) NOT NULL DEFAULT '',
                user_agent VARCHAR(512) NOT NULL DEFAULT '',
                delivery_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                fixed BOOLEAN,
                created_at DATETIME NOT NULL,
                closed_at DATETIME,
                resolution_note TEXT,
                delivered_at DATETIME,
                PRIMARY KEY (id),
                CONSTRAINT uq_bug_report_idempotency_key
                    UNIQUE (idempotency_key),
                CONSTRAINT ck_bug_report_resolution_state CHECK (
                    (fixed IS NULL AND closed_at IS NULL AND resolution_note IS NULL)
                    OR (fixed = 1 AND closed_at IS NOT NULL)
                ),
                FOREIGN KEY(user_id) REFERENCES user (id) ON DELETE SET NULL
            )
            """
        )
    )
    db.session.execute(
        text(
            """
            INSERT INTO bug_report_upgrade (
                id, user_id, idempotency_key, description, page_url,
                user_agent, delivery_status, fixed, created_at, closed_at,
                resolution_note, delivered_at
            )
            SELECT
                id, user_id, idempotency_key, description, page_url,
                user_agent, delivery_status,
                CASE
                    WHEN fixed = 1 AND closed_at IS NOT NULL THEN 1
                    ELSE NULL
                END,
                created_at,
                CASE
                    WHEN fixed = 1 AND closed_at IS NOT NULL THEN closed_at
                    ELSE NULL
                END,
                CASE
                    WHEN fixed = 1 AND closed_at IS NOT NULL THEN resolution_note
                    ELSE NULL
                END,
                delivered_at
            FROM bug_report
            """
        )
    )
    db.session.execute(text("DROP TABLE bug_report"))
    db.session.execute(
        text("ALTER TABLE bug_report_upgrade RENAME TO bug_report")
    )
    db.session.execute(
        text(
            "CREATE UNIQUE INDEX uq_bug_report_user_created_at "
            "ON bug_report(user_id, created_at)"
        )
    )
    db.session.execute(
        text("CREATE INDEX ix_bug_report_user_id ON bug_report(user_id)")
    )
    db.session.execute(
        text("CREATE INDEX ix_bug_report_fixed ON bug_report(fixed)")
    )
    db.session.execute(
        text("CREATE INDEX ix_bug_report_created_at ON bug_report(created_at)")
    )
    db.session.commit()
