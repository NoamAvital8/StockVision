"""Model-level coverage for forum persistence and integrity constraints."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from flask import Flask
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from website import create_app, db
from website.forum_models import (
    ForumComment,
    ForumCommentCreation,
    ForumCommentDislike,
    ForumCommentLike,
    ForumDiscussionCreation,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from website.models import NotificationEvent, User, utc_now
from website.services import database_service


def _user(name: str) -> User:
    """Return a valid transient user for an isolated model test."""
    user = User(
        username=name,
        email=f"{name.lower()}@example.com",
        email_verified_at=utc_now(),
    )
    user.set_password("StrongPass123!")
    return user


def test_forum_tables_are_registered_with_shared_metadata(app: Flask) -> None:
    """Create forum tables with nullable, delete-to-null content authors."""
    with app.app_context():
        schema = inspect(db.engine)
        table_names = set(schema.get_table_names())

        for table_name in ("forum_post", "forum_comment"):
            columns = {
                column["name"]: column
                for column in schema.get_columns(table_name)
            }
            assert columns["author_id"]["nullable"] is True
            author_key = next(
                foreign_key
                for foreign_key in schema.get_foreign_keys(table_name)
                if tuple(foreign_key["constrained_columns"]) == ("author_id",)
            )
            assert author_key["options"]["ondelete"].upper() == "SET NULL"

    assert {
        "forum_post",
        "forum_comment",
        "forum_post_like",
        "forum_comment_like",
        "forum_post_dislike",
        "forum_comment_dislike",
        "forum_discussion_creation",
        "forum_comment_creation",
    } <= table_names


def test_legacy_sqlite_forum_authors_migrate_to_anonymous_retention(
    tmp_path: Path,
) -> None:
    """Upgrade cascade-delete authors without losing legacy forum content.

    :param tmp_path: Isolated directory for a pre-upgrade SQLite database.
    :return: Nothing. Both author keys become nullable/SET NULL, existing text
        survives migration, and deleting the user anonymizes both records.
    """
    database_path = tmp_path / "legacy-forum.db"
    timestamp = "2026-08-24 10:00:00"
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE user (
                id INTEGER NOT NULL PRIMARY KEY,
                username VARCHAR(30) NOT NULL UNIQUE,
                email VARCHAR(255) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                email_verified_at DATETIME,
                session_version INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME NOT NULL
            );
            CREATE TABLE forum_post (
                id INTEGER NOT NULL PRIMARY KEY,
                author_id INTEGER NOT NULL,
                subject VARCHAR(160) NOT NULL,
                body TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(author_id) REFERENCES user (id) ON DELETE CASCADE
            );
            CREATE TABLE forum_comment (
                id INTEGER NOT NULL PRIMARY KEY,
                post_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                parent_comment_id INTEGER,
                body TEXT NOT NULL,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                FOREIGN KEY(post_id) REFERENCES forum_post (id) ON DELETE CASCADE,
                FOREIGN KEY(author_id) REFERENCES user (id) ON DELETE CASCADE,
                FOREIGN KEY(parent_comment_id)
                    REFERENCES forum_comment (id) ON DELETE SET NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO user VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, "LegacyForumAuthor", "legacy@example.com", "hash", timestamp, 0, timestamp),
        )
        connection.execute(
            "INSERT INTO forum_post VALUES (?, ?, ?, ?, ?, ?)",
            (1, 1, "Legacy retained discussion", "Keep legacy post text.", timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO forum_comment VALUES (?, ?, ?, ?, ?, ?, ?)",
            (1, 1, 1, None, "Keep legacy comment text.", timestamp, timestamp),
        )
        connection.commit()
    finally:
        connection.close()

    migrated_app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "HOME_MARKET_DATA_ENABLED": False,
            "TURNSTILE_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
        }
    )
    with migrated_app.app_context():
        schema = inspect(db.engine)
        for table_name in ("forum_post", "forum_comment"):
            columns = {
                column["name"]: column
                for column in schema.get_columns(table_name)
            }
            assert columns["author_id"]["nullable"] is True
            author_key = next(
                foreign_key
                for foreign_key in schema.get_foreign_keys(table_name)
                if tuple(foreign_key["constrained_columns"]) == ("author_id",)
            )
            assert author_key["options"]["ondelete"].upper() == "SET NULL"

        assert db.session.get(ForumPost, 1).body == "Keep legacy post text."
        assert db.session.get(ForumComment, 1).body == "Keep legacy comment text."
        db.session.delete(db.session.get(User, 1))
        db.session.commit()
        assert db.session.get(ForumPost, 1).author_id is None
        assert db.session.get(ForumComment, 1).author_id is None
        db.engine.dispose()


def test_legacy_postgresql_forum_authors_migrate_to_anonymous_retention(
    app: Flask,
) -> None:
    """Replace legacy PostgreSQL cascade keys and preserve their content.

    :param app: Test application backed by PostgreSQL in CI.
    :return: Nothing. The old constraints are upgraded in place and account
        deletion leaves the post and comment with anonymous authors.
    """
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("PostgreSQL-only forum author migration coverage.")
        author = _user("LegacyPostgresForumAuthor")
        db.session.add(author)
        db.session.flush()
        post = ForumPost(
            author_id=author.id,
            subject="Legacy PostgreSQL retained discussion",
            body="Keep the PostgreSQL post.",
        )
        db.session.add(post)
        db.session.flush()
        comment = ForumComment(
            post_id=post.id,
            author_id=author.id,
            body="Keep the PostgreSQL comment.",
        )
        db.session.add(comment)
        db.session.commit()
        author_id = author.id
        post_id = post.id
        comment_id = comment.id

        schema = inspect(db.engine)
        preparer = db.engine.dialect.identifier_preparer
        for table_name in ("forum_post", "forum_comment"):
            author_key = next(
                foreign_key
                for foreign_key in schema.get_foreign_keys(table_name)
                if tuple(foreign_key["constrained_columns"]) == ("author_id",)
            )
            db.session.execute(
                text(
                    f"ALTER TABLE {preparer.quote(table_name)} DROP CONSTRAINT "
                    f"{preparer.quote(str(author_key['name']))}"
                )
            )
            db.session.execute(
                text(
                    f"ALTER TABLE {preparer.quote(table_name)} "
                    "ALTER COLUMN author_id SET NOT NULL"
                )
            )
            db.session.execute(
                text(
                    f"ALTER TABLE {preparer.quote(table_name)} ADD CONSTRAINT "
                    f"legacy_{table_name}_author_fk FOREIGN KEY (author_id) "
                    'REFERENCES "user" (id) ON DELETE CASCADE'
                )
            )
        db.session.commit()

        database_service.ensure_forum_schema()
        migrated_schema = inspect(db.engine)
        for table_name in ("forum_post", "forum_comment"):
            columns = {
                column["name"]: column
                for column in migrated_schema.get_columns(table_name)
            }
            assert columns["author_id"]["nullable"] is True
            author_key = next(
                foreign_key
                for foreign_key in migrated_schema.get_foreign_keys(table_name)
                if tuple(foreign_key["constrained_columns"]) == ("author_id",)
            )
            assert author_key["options"]["ondelete"].upper() == "SET NULL"

        db.session.delete(db.session.get(User, author_id))
        db.session.commit()
        assert db.session.get(ForumPost, post_id).author_id is None
        assert db.session.get(ForumComment, comment_id).author_id is None


def test_forum_schema_backfills_quota_ledgers_and_preserves_delete_history(
    app: Flask,
) -> None:
    """Backfill existing content and prevent deletion-based quota evasion.

    :param app: Isolated Flask application owning the forum schema.
    :return: Nothing. The migration is idempotent, an individual comment
        leaves its ledger, a deleted post leaves its 24-hour creation record,
        and post-scoped comment ledgers are removed with the discussion.
    """
    with app.app_context():
        author = _user("QuotaBackfillAuthor")
        db.session.add(author)
        db.session.flush()
        post = ForumPost(
            author_id=author.id,
            subject="Quota backfill",
            body="Body",
        )
        db.session.add(post)
        db.session.flush()
        comment = ForumComment(
            post_id=post.id,
            author_id=author.id,
            body="Backfilled comment",
        )
        db.session.add(comment)
        db.session.commit()
        post_id = post.id
        comment_id = comment.id

        assert ForumDiscussionCreation.query.count() == 0
        assert ForumCommentCreation.query.count() == 0
        database_service.ensure_forum_schema()
        database_service.ensure_forum_schema()
        assert ForumDiscussionCreation.query.count() == 1
        assert ForumCommentCreation.query.count() == 1

        db.session.delete(comment)
        db.session.commit()
        comment_ledger = ForumCommentCreation.query.one()
        assert comment_ledger.comment_id is None

        db.session.delete(post)
        db.session.commit()
        discussion_ledger = ForumDiscussionCreation.query.one()
        assert discussion_ledger.post_id is None
        assert discussion_ledger.user_id == author.id
        assert ForumCommentCreation.query.count() == 0
        assert db.session.get(ForumPost, post_id) is None
        assert db.session.get(ForumComment, comment_id) is None


def test_forum_models_persist_thread_and_unique_likes(app: Flask) -> None:
    """Persist a reply tree and enforce one like per user and target."""
    with app.app_context():
        author = _user("ForumAuthor")
        reader = _user("ForumReader")
        db.session.add_all([author, reader])
        db.session.flush()

        post = ForumPost(author_id=author.id, subject="A valid subject", body="Body")
        db.session.add(post)
        db.session.flush()
        direct = ForumComment(post_id=post.id, author_id=reader.id, body="Direct")
        db.session.add(direct)
        db.session.flush()
        reply = ForumComment(
            post_id=post.id,
            author_id=author.id,
            parent_comment_id=direct.id,
            body="Reply",
        )
        db.session.add_all(
            [
                reply,
                ForumPostLike(user_id=reader.id, post_id=post.id),
                ForumCommentLike(user_id=author.id, comment_id=direct.id),
            ]
        )
        db.session.commit()

        assert reply.parent_comment_id == direct.id
        assert ForumPostLike.query.count() == 1
        assert ForumCommentLike.query.count() == 1

        db.session.add(ForumPostLike(user_id=reader.id, post_id=post.id))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_forum_models_enforce_unique_dislikes(app: Flask) -> None:
    """Enforce one dislike per user and target, the same way likes are."""
    with app.app_context():
        author = _user("DislikeModelAuthor")
        reader = _user("DislikeModelReader")
        db.session.add_all([author, reader])
        db.session.flush()

        post = ForumPost(author_id=author.id, subject="A valid subject", body="Body")
        db.session.add(post)
        db.session.flush()
        comment = ForumComment(post_id=post.id, author_id=reader.id, body="Direct")
        db.session.add(comment)
        db.session.flush()
        db.session.add_all(
            [
                ForumPostDislike(user_id=reader.id, post_id=post.id),
                ForumCommentDislike(user_id=author.id, comment_id=comment.id),
            ]
        )
        db.session.commit()

        assert ForumPostDislike.query.count() == 1
        assert ForumCommentDislike.query.count() == 1

        db.session.add(ForumPostDislike(user_id=reader.id, post_id=post.id))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("x", "valid body"),
        ("valid subject", "   "),
        ("s" * 161, "valid body"),
    ],
)
def test_forum_post_database_constraints_reject_invalid_text(
    app: Flask,
    subject: str,
    body: str,
) -> None:
    """Protect content invariants even when a caller bypasses route validation."""
    with app.app_context():
        author = _user("ConstraintAuthor")
        db.session.add(author)
        db.session.flush()
        db.session.add(ForumPost(author_id=author.id, subject=subject, body=body))

        # An over-length subject can be rejected two ways depending on the
        # database: SQLite has no VARCHAR(160) width enforcement and only
        # the CHECK constraint fires (IntegrityError); PostgreSQL enforces
        # the column width first and raises DataError before the CHECK
        # constraint is ever evaluated. Both mean the same thing: invalid
        # content was rejected.
        with pytest.raises((IntegrityError, DataError)):
            db.session.commit()
        db.session.rollback()


def test_fallback_notification_survives_source_post_deletion(app: Flask) -> None:
    """Keep a delivered forum event after its discussion is deleted."""
    with app.app_context():
        author = _user("DurableAuthor")
        actor = _user("DurableActor")
        db.session.add_all([author, actor])
        db.session.flush()
        post = ForumPost(author_id=author.id, subject="Durable event", body="Body")
        db.session.add(post)
        db.session.flush()
        comment = ForumComment(post_id=post.id, author_id=actor.id, body="Comment")
        db.session.add(comment)
        db.session.flush()
        event = NotificationEvent(
            user_id=author.id,
            event_type="forum_post_comment",
            idempotency_key=f"forum:forum_post_comment:{comment.id}:{author.id}",
            title="Title",
            body="Message",
            target_url=f"/forum/posts/{post.id}#comment-{comment.id}",
            source_type="forum_comment",
            source_id=str(comment.id),
            payload={"actor_user_id": actor.id, "post_id": post.id},
        )
        db.session.add(event)
        db.session.commit()
        event_id = event.id
        post_id = post.id
        comment_id = comment.id

        db.session.delete(post)
        db.session.commit()

        stored = db.session.get(NotificationEvent, event_id)
        assert stored is not None
        assert stored.payload["post_id"] == post_id
        assert stored.source_id == str(comment_id)
