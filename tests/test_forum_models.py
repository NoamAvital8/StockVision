"""Model-level coverage for forum persistence and integrity constraints."""

from __future__ import annotations

import pytest
from flask import Flask
from sqlalchemy import inspect
from sqlalchemy.exc import DataError, IntegrityError

from website import db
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
    """Create every isolated forum table through the normal application DB."""
    with app.app_context():
        table_names = set(inspect(db.engine).get_table_names())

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
