"""Safety and startup coverage for forum and chat demonstration seeds."""

from __future__ import annotations

import pytest
from flask import Flask
from sqlalchemy.exc import OperationalError

from website import create_app, db
from website.forum_models import (
    ForumComment,
    ForumCommentDislike,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from website.models import BugReport, User
from website.services import chat_demo_seed_service, forum_seed_service

from .helpers import create_user


CHAT_DEMO_PASSWORD = "ChatDemoPass123!"


def _demo_profiles() -> list[User]:
    """Return all reserved demonstration profiles in username order."""
    return (
        User.query.filter(
            User.username.like(f"{forum_seed_service.DEMO_PROFILE_PREFIX}%")
        )
        .order_by(User.username.asc())
        .all()
    )


def test_cold_seed_is_safe_complete_and_idempotent(app: Flask) -> None:
    """Create deterministic public examples once with disabled identities."""
    with app.app_context():
        assert forum_seed_service.seed_forum_if_empty() is True
        assert forum_seed_service.seed_forum_if_empty() is False

        profiles = _demo_profiles()
        assert len(profiles) == 3
        assert all(
            profile.email.endswith("@example.invalid") for profile in profiles
        )
        assert all(profile.email_verified_at is None for profile in profiles)
        assert all(not profile.check_password("anything") for profile in profiles)

        assert ForumPost.query.count() == 3
        assert ForumComment.query.count() == 3
        assert ForumPostLike.query.count() == 2
        assert ForumPostDislike.query.count() == 1
        assert ForumCommentLike.query.count() == 1
        assert ForumCommentDislike.query.count() == 0
        reports = BugReport.query.order_by(BugReport.created_at.asc()).all()
        assert len(reports) == 2
        assert all(report.user in profiles for report in reports)
        assert all(report.fixed is None for report in reports)
        assert all(report.delivery_status == "demo_seeded" for report in reports)
        assert all(report.delivered_at is None for report in reports)
        assert "could not find the stock" in reports[0].description
        assert "does not appear on the site" in reports[1].description
        assert all(post.author in profiles for post in ForumPost.query.all())
        assert all(
            comment.author in profiles for comment in ForumComment.query.all()
        )


def test_enabled_cold_seed_runs_during_application_startup() -> None:
    """Populate an empty runtime automatically when startup enables the seed."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "FORUM_COLD_SEED_ENABLED": True,
        }
    )

    with application.app_context():
        assert application.config["FORUM_COLD_SEED_ENABLED"] is True
        assert len(_demo_profiles()) == 3
        assert ForumPost.query.count() == 3
        assert ForumComment.query.count() == 3
        assert BugReport.query.count() == 2


def test_existing_forum_content_is_never_supplemented(
    app: Flask,
) -> None:
    """Leave an established community unchanged even without a demo marker."""
    author = create_user(app, "ExistingForumAuthor")
    with app.app_context():
        db.session.add(
            ForumPost(
                author_id=author.id,
                subject="Existing community discussion",
                body="Real community content must remain the only content.",
            )
        )
        db.session.commit()

        assert forum_seed_service.seed_forum_if_empty() is False
        assert ForumPost.query.count() == 1
        assert _demo_profiles() == []
        assert BugReport.query.count() == 0


def test_demo_marker_prevents_deleted_examples_from_reappearing(app: Flask) -> None:
    """Treat reserved profiles as a permanent marker after sample deletion."""
    with app.app_context():
        assert forum_seed_service.seed_forum_if_empty() is True
        for post in ForumPost.query.all():
            db.session.delete(post)
        db.session.commit()

        assert ForumPost.query.count() == 0
        assert len(_demo_profiles()) == 3
        assert forum_seed_service.seed_forum_if_empty() is False
        assert ForumPost.query.count() == 0
        assert BugReport.query.count() == 2


def test_existing_forum_seed_receives_bug_report_backfill_once(app: Flask) -> None:
    """Upgrade the earlier forum-only demo seed without duplicating reports."""
    with app.app_context():
        assert forum_seed_service.seed_forum_if_empty() is True
        BugReport.query.delete()
        db.session.commit()

        assert forum_seed_service.seed_forum_if_empty() is False
        assert BugReport.query.count() == 2
        assert forum_seed_service.seed_forum_if_empty() is False
        assert BugReport.query.count() == 2


def test_cold_seed_rolls_back_every_row_when_commit_fails(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expose a controlled failure without leaving partial demo content."""
    with app.app_context():
        def fail_commit() -> None:
            raise OperationalError("INSERT", {}, RuntimeError("seed failed"))

        monkeypatch.setattr(db.session, "commit", fail_commit)
        with pytest.raises(forum_seed_service.ForumSeedError):
            forum_seed_service.seed_forum_if_empty()

        assert _demo_profiles() == []
        assert ForumPost.query.count() == 0
        assert ForumComment.query.count() == 0
        assert BugReport.query.count() == 0


def test_chat_demo_seed_creates_login_users_and_real_private_message(
    app: Flask,
) -> None:
    """Create two verified users once and prove they can exchange a chat."""
    with app.app_context():
        assert (
            chat_demo_seed_service.seed_chat_demo_users(CHAT_DEMO_PASSWORD)
            == 2
        )
        assert (
            chat_demo_seed_service.seed_chat_demo_users(CHAT_DEMO_PASSWORD)
            == 0
        )
        alice = User.query.filter_by(username="ChatDemoAlice").one()
        bob = User.query.filter_by(username="ChatDemoBob").one()
        assert alice.email_verified_at is not None
        assert bob.email_verified_at is not None
        assert alice.check_password(CHAT_DEMO_PASSWORD)
        assert bob.check_password(CHAT_DEMO_PASSWORD)
        alice_email = alice.email
        bob_email = bob.email
        alice_id = alice.id
        bob_id = bob.id

    alice_client = app.test_client()
    bob_client = app.test_client()
    assert alice_client.post(
        "/login",
        data={"email": alice_email, "password": CHAT_DEMO_PASSWORD},
    ).status_code == 302
    assert bob_client.post(
        "/login",
        data={"email": bob_email, "password": CHAT_DEMO_PASSWORD},
    ).status_code == 302

    sent = alice_client.post(
        f"/chat/with/{bob_id}/messages",
        data={
            "body": "Cold-seeded users can test this private chat.",
            "client_token": "34e13e67-48ce-464f-a5a2-5e7e73850628",
        },
        headers={"Accept": "application/json"},
    )
    assert sent.status_code == 201
    history = bob_client.get(
        f"/chat/with/{alice_id}/messages",
        headers={"Accept": "application/json"},
    )
    assert history.status_code == 200
    assert history.get_json()["messages"][0]["body"] == (
        "Cold-seeded users can test this private chat."
    )


def test_enabled_chat_demo_seed_runs_during_application_startup() -> None:
    """Run the opt-in login-capable seed from the normal startup path."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "CHAT_DEMO_SEED_ENABLED": True,
            "CHAT_DEMO_PASSWORD": CHAT_DEMO_PASSWORD,
        }
    )

    with application.app_context():
        users = User.query.filter(
            User.username.in_(("ChatDemoAlice", "ChatDemoBob"))
        ).all()
        assert len(users) == 2
        assert all(user.email_verified_at is not None for user in users)


def test_chat_demo_seed_rejects_invalid_password_and_identity_collision(
    app: Flask,
) -> None:
    """Fail closed instead of creating weak or conflicting demo accounts."""
    with app.app_context():
        with pytest.raises(chat_demo_seed_service.ChatDemoSeedError):
            chat_demo_seed_service.seed_chat_demo_users("")

    create_user(app, "ChatDemoAlice")
    with app.app_context():
        with pytest.raises(chat_demo_seed_service.ChatDemoSeedError):
            chat_demo_seed_service.seed_chat_demo_users(CHAT_DEMO_PASSWORD)
        assert User.query.filter_by(username="ChatDemoBob").first() is None


def test_chat_demo_seed_rolls_back_both_users_when_commit_fails(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Leave no half-created login identities after persistence failure."""
    with app.app_context():
        def fail_commit() -> None:
            raise OperationalError("INSERT", {}, RuntimeError("seed failed"))

        monkeypatch.setattr(db.session, "commit", fail_commit)
        with pytest.raises(chat_demo_seed_service.ChatDemoSeedError):
            chat_demo_seed_service.seed_chat_demo_users(CHAT_DEMO_PASSWORD)

        assert User.query.filter(
            User.username.in_(("ChatDemoAlice", "ChatDemoBob"))
        ).count() == 0
