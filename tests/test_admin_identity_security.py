from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import Flask

from website import create_app, db
from website.models import AdminUser, User

from .helpers import create_user


def test_unverified_user_id_grant_does_not_authorize_account(app: Flask) -> None:
    """Administrator authorization additionally requires verified email ownership.

    Args:
        app: Isolated Flask application containing the test account.

    Returns:
        None. The unverified account remains non-administrative.
    """
    user = create_user(app, "Alice", verified=False)
    with app.app_context():
        persisted = db.session.get(User, user.id)
        db.session.add(AdminUser(user_id=persisted.id, email=persisted.email))
        db.session.commit()

        assert persisted.is_admin is False


def test_grant_admin_cli_binds_verified_user_id(app: Flask) -> None:
    """Bootstrap administrator access only for an existing verified account.

    Args:
        app: Isolated Flask application used by the CLI runner.

    Returns:
        None. Assertions verify rejection and the final user-ID grant.
    """
    verified = create_user(app, "Alice")
    create_user(app, "Bob", verified=False)
    runner = app.test_cli_runner()

    assert runner.invoke(args=["grant-admin", "missing@example.com"]).exit_code == 1
    assert runner.invoke(args=["grant-admin", "bob@example.com"]).exit_code == 1
    granted = runner.invoke(args=["grant-admin", "ALICE@example.com"])

    assert granted.exit_code == 0
    with app.app_context():
        record = AdminUser.query.one()
        assert record.user_id == verified.id
        assert record.email == "alice@example.com"
        assert db.session.get(User, verified.id).is_admin is True


def test_all_legacy_email_grants_are_removed_during_upgrade(
    tmp_path: Path,
) -> None:
    """Upgrade a legacy database without trusting any email-only admin grant.

    Args:
        tmp_path: Isolated location for the legacy SQLite database.

    Returns:
        None. Existing accounts remain verified but every old grant is removed.
    """
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        CREATE TABLE user (
            id INTEGER PRIMARY KEY,
            username VARCHAR(30) NOT NULL UNIQUE,
            email VARCHAR(255) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE admin_user (
            id INTEGER PRIMARY KEY,
            email VARCHAR(255) NOT NULL UNIQUE,
            added_by_user_id INTEGER,
            created_at DATETIME NOT NULL
        );
        INSERT INTO user
            (id, username, email, password_hash, created_at)
        VALUES
            (1, 'Alice', 'alice@example.com', 'legacy-hash', '2026-01-01');
        INSERT INTO admin_user
            (id, email, added_by_user_id, created_at)
        VALUES
            (1, 'alice@example.com', NULL, '2026-01-01'),
            (2, 'admin@example.com', NULL, '2026-01-01');
        """
    )
    connection.commit()
    connection.close()

    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
        }
    )

    with application.app_context():
        alice = db.session.get(User, 1)
        grants = AdminUser.query.all()
        assert alice.email_verified_at is not None
        assert alice.session_version == 0
        assert grants == []
        assert alice.is_admin is False
