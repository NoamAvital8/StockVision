"""Positive and negative coverage for the final proposal/forum completion."""

from __future__ import annotations

import io

from PIL import Image

from website import create_app, db
from website.forum_models import ForumComment, ForumPost, ForumPostLike
from website.models import NotificationEvent, User, UserPreference
from website.services import (
    forum_notification_service,
    forum_seed_service,
    market_content_service,
)

from .helpers import create_user, login_as


def _png_bytes() -> bytes:
    """Return a genuine tiny PNG for the real image validator."""
    output = io.BytesIO()
    Image.new("RGB", (3, 3), color=(30, 120, 210)).save(output, format="PNG")
    return output.getvalue()


def test_comment_image_is_validated_served_and_deleted(app, client) -> None:
    """A valid comment image is public only while its comment references it."""
    author = create_user(app, "CommentMediaOwner")
    with app.app_context():
        post = ForumPost(
            author_id=author.id,
            subject="Comment media test",
            body="Discussion body",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    login_as(client, "CommentMediaOwner")

    response = client.post(
        f"/forum/posts/{post_id}/comments",
        data={
            "body": "A comment with a verified image.",
            "image": (io.BytesIO(_png_bytes()), "evidence.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app.app_context():
        comment = ForumComment.query.one()
        assert comment.image_filename is not None
        assert comment.video_filename is None
        comment_id = comment.id
        filename = comment.image_filename
    served = client.get(f"/forum/uploads/{filename}")
    assert served.status_code == 200
    assert served.mimetype == "image/png"
    assert client.post(f"/forum/comments/{comment_id}/delete").status_code == 302
    assert client.get(f"/forum/uploads/{filename}").status_code == 404


def test_comment_rejects_image_and_video_without_partial_state(app, client) -> None:
    """The XOR media contract returns 400 before storing a comment or file."""
    author = create_user(app, "CommentMediaReject")
    with app.app_context():
        post = ForumPost(
            author_id=author.id,
            subject="Reject dual comment media",
            body="Discussion body",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    login_as(client, "CommentMediaReject")

    response = client.post(
        f"/forum/posts/{post_id}/comments",
        data={
            "body": "This must not persist.",
            "image": (io.BytesIO(_png_bytes()), "photo.png"),
            "video": (io.BytesIO(b"not-even-probed"), "clip.mp4"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    with app.app_context():
        assert ForumComment.query.count() == 0


def test_reaction_creates_owner_event_feed_and_personal_rollup(app, client) -> None:
    """A non-self like is atomic, private to the owner feed, and rolled up."""
    owner = create_user(app, "ReactionOwner")
    actor = create_user(app, "ReactionActor")
    with app.app_context():
        post = ForumPost(
            author_id=owner.id,
            subject="Reaction visibility",
            body="Discussion body",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    login_as(client, "ReactionActor")
    assert client.post(f"/forum/posts/{post_id}/like").status_code == 302
    with app.app_context():
        assert ForumPostLike.query.filter_by(
            user_id=actor.id,
            post_id=post_id,
        ).count() == 1
        event = NotificationEvent.query.one()
        assert event.user_id == owner.id
        assert event.event_type == "forum_post_like"
        event_id = event.id
    client.post("/logout")
    login_as(client, "ReactionOwner")

    feed = client.get("/api/notifications/forum?after_id=0")
    assert feed.status_code == 200
    assert feed.get_json()["events"][0]["id"] == event_id
    detail = client.get(f"/forum/posts/{post_id}").get_data(as_text=True)
    assert "ReactionActor" in detail
    activity = client.get("/forum/me").get_data(as_text=True)
    assert 'data-received-likes="1"' in activity
    client.post("/logout")
    login_as(client, "ReactionActor")
    assert client.get("/api/notifications/forum?after_id=0").get_json()["events"] == []


def test_forum_notification_cursor_and_account_preferences_errors(app, client) -> None:
    """Malformed cursors/settings return defined 400 responses without writes."""
    user = create_user(app, "CompletionValidation")
    login_as(client, "CompletionValidation")

    assert client.get("/api/notifications/forum?after_id=-1").status_code == 400
    assert client.get("/api/notifications/forum?after_id=not-a-number").status_code == 400
    assert client.post(
        "/account/preferences",
        data={"theme": "neon", "forum_live_notifications": "on"},
    ).status_code == 400
    with app.app_context():
        assert db.session.get(UserPreference, user.id) is None


def test_self_reaction_is_saved_without_notification(app, client) -> None:
    """A user may react to their post, but must not notify themselves."""
    owner = create_user(app, "SelfReactionOwner")
    with app.app_context():
        post = ForumPost(
            author_id=owner.id,
            subject="Self reaction suppression",
            body="Discussion body",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    login_as(client, "SelfReactionOwner")

    assert client.post(f"/forum/posts/{post_id}/like").status_code == 302
    with app.app_context():
        assert ForumPostLike.query.count() == 1
        assert NotificationEvent.query.count() == 0


def test_reaction_notification_failure_returns_503_and_rolls_back(
    app,
    client,
    monkeypatch,
) -> None:
    """Reaction and event are atomic when notification creation fails."""
    owner = create_user(app, "ReactionRollbackOwner")
    create_user(app, "ReactionRollbackActor")
    with app.app_context():
        post = ForumPost(
            author_id=owner.id,
            subject="Reaction rollback",
            body="Discussion body",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    login_as(client, "ReactionRollbackActor")

    def fail_notification(*_args, **_kwargs):
        """Raise a deterministic domain failure after reaction flush."""
        raise ValueError("forced notification failure")

    monkeypatch.setattr(
        forum_notification_service,
        "record_reaction_notification",
        fail_notification,
    )
    response = client.post(f"/forum/posts/{post_id}/like")

    assert response.status_code == 503
    with app.app_context():
        assert ForumPostLike.query.count() == 0
        assert NotificationEvent.query.count() == 0


def test_account_preferences_persist_and_control_rendered_live_script(app, client) -> None:
    """A valid preference update changes theme and disables forum polling."""
    user = create_user(app, "CompletionPreference")
    login_as(client, "CompletionPreference")

    response = client.post(
        "/account/preferences",
        data={"theme": "light"},
    )

    assert response.status_code == 302
    page = client.get("/account").get_data(as_text=True)
    assert 'class=" theme-light"' in page or "theme-light" in page
    assert "forum_notifications.js" not in page
    with app.app_context():
        preference = db.session.get(UserPreference, user.id)
        assert preference is not None
        assert preference.theme == "light"
        assert preference.forum_live_notifications is False


def test_cold_seed_is_safe_idempotent_and_non_login_capable(app) -> None:
    """Cold seed creates public examples once with disabled demo profiles."""
    with app.app_context():
        assert forum_seed_service.seed_forum_if_empty() is True
        assert forum_seed_service.seed_forum_if_empty() is False
        profiles = User.query.filter(
            User.username.like(f"{forum_seed_service.DEMO_PROFILE_PREFIX}%")
        ).all()
        assert len(profiles) == 3
        assert all(profile.email_verified_at is None for profile in profiles)
        assert all(not profile.check_password("anything") for profile in profiles)
        assert ForumPost.query.count() == 3
        assert ForumComment.query.count() == 3


def test_market_news_normalization_rejects_unsafe_links() -> None:
    """Only bounded HTTPS provider items reach the market-news template."""
    safe = market_content_service._normalize_news_item(
        {
            "content": {
                "title": "Real market headline",
                "summary": "Provider summary",
                "provider": {"displayName": "Publisher"},
                "clickThroughUrl": {"url": "https://finance.yahoo.com/news/item"},
                "pubDate": "2026-08-26T08:00:00Z",
            }
        }
    )
    assert safe is not None
    assert safe["publisher"] == "Publisher"
    assert market_content_service._normalize_news_item(
        {"title": "Unsafe", "link": "javascript:alert(1)"}
    ) is None


def test_market_overview_has_explicit_unavailable_state_in_tests(client) -> None:
    """Network-disabled tests render 200 without fake market/news values."""
    response = client.get("/market-overview")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "לא מוצג ערך דוגמה" in html
    assert "לא מוצגות כותרות דוגמה" in html


def test_preference_updates_are_rate_limited_per_authenticated_user() -> None:
    """The eleventh preference write in one minute returns HTTP 429."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": "completion-preference-limit",
        }
    )
    create_user(application, "PreferenceRateUser")
    rate_client = application.test_client()
    login_as(rate_client, "PreferenceRateUser")
    for _ in range(10):
        assert rate_client.post(
            "/account/preferences",
            data={"theme": "dark", "forum_live_notifications": "on"},
        ).status_code == 302
    limited = rate_client.post(
        "/account/preferences",
        data={"theme": "dark", "forum_live_notifications": "on"},
    )
    assert limited.status_code == 429
    assert limited.headers["Retry-After"]


def test_new_market_and_forum_feed_reads_are_rate_limited() -> None:
    """The new public and authenticated polling routes return HTTP 429."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": "completion-new-read-limits",
        }
    )
    create_user(application, "CompletionReadRateUser")
    rate_client = application.test_client()
    login_as(rate_client, "CompletionReadRateUser")

    for _ in range(30):
        assert rate_client.get("/market-overview").status_code == 200
    market_limited = rate_client.get("/market-overview")
    assert market_limited.status_code == 429
    assert market_limited.headers["Retry-After"]

    for _ in range(60):
        assert rate_client.get(
            "/api/notifications/forum?after_id=0"
        ).status_code == 200
    feed_limited = rate_client.get("/api/notifications/forum?after_id=0")
    assert feed_limited.status_code == 429
    assert feed_limited.headers["Retry-After"]
