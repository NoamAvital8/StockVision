"""Safety and startup coverage for cold-seeded forum demonstration data."""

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
from website.services import forum_seed_service

from .helpers import create_user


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
