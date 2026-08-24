"""Backward-compatible schema migration coverage for persisted bug reports."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import inspect, text

from website import create_app, db
from website.models import BugReport


def test_legacy_bug_report_table_gains_resolution_fields_and_natural_key(
    tmp_path: Path,
) -> None:
    """Upgrade an old table in place without deleting its existing report.

    :param tmp_path: Isolated location for the legacy SQLite database.
    :return: Nothing. Assertions verify columns, unique key, and retained text.
    """
    database_path = tmp_path / "legacy-bug-report.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        CREATE TABLE user (
            id INTEGER PRIMARY KEY,
            username VARCHAR(30) NOT NULL UNIQUE,
            email VARCHAR(255) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            email_verified_at DATETIME,
            session_version INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE bug_report (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            idempotency_key VARCHAR(64) NOT NULL UNIQUE,
            description TEXT NOT NULL,
            page_url VARCHAR(2048) NOT NULL DEFAULT '',
            user_agent VARCHAR(512) NOT NULL DEFAULT '',
            delivery_status VARCHAR(32) NOT NULL DEFAULT 'pending',
            created_at DATETIME NOT NULL,
            delivered_at DATETIME,
            FOREIGN KEY(user_id) REFERENCES user(id)
        );
        INSERT INTO user(
            id, username, email, password_hash, email_verified_at,
            session_version, created_at
        ) VALUES (
            1, 'LegacyReporter', 'legacy@example.com', 'unused',
            '2026-08-20 10:00:00', 0, '2026-08-20 10:00:00'
        );
        INSERT INTO bug_report(
            id, user_id, idempotency_key, description, created_at
        ) VALUES (
            1, 1,
            'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
            'Retain this existing report.', '2026-08-20 11:00:00'
        );
        """
    )
    connection.commit()
    connection.close()

    application = create_app(
        {
            "TESTING": True,
            "INSTANCE_PATH": str(tmp_path / "instance"),
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
        }
    )

    with application.app_context():
        schema = inspect(db.engine)
        column_rows = {
            column["name"]: column
            for column in schema.get_columns("bug_report")
        }
        columns = set(column_rows)
        indexes = schema.get_indexes("bug_report")
        foreign_keys = schema.get_foreign_keys("bug_report")
        report = BugReport.query.one()

        assert {"fixed", "closed_at", "resolution_note"}.issubset(columns)
        assert any(
            index["unique"]
            and set(index["column_names"]) == {"user_id", "created_at"}
            for index in indexes
        )
        assert report.description == "Retain this existing report."
        assert report.fixed is None
        assert report.closed_at is None
        assert report.resolution_note is None
        assert column_rows["user_id"]["nullable"] is True
        assert any(
            foreign_key["constrained_columns"] == ["user_id"]
            and str(
                (foreign_key.get("options") or {}).get("ondelete") or ""
            ).upper()
            == "SET NULL"
            for foreign_key in foreign_keys
        )

        db.session.execute(text('DELETE FROM "user" WHERE id = 1'))
        db.session.commit()
        retained_report = BugReport.query.one()
        assert retained_report.description == "Retain this existing report."
        assert retained_report.user_id is None
