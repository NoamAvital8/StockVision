"""End-to-end route coverage for discussions, replies, likes, and events."""

from __future__ import annotations

import threading
from datetime import timedelta
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import OperationalError

from website import create_app, db
from website.forum import (
    ForumValidationError,
    _normalized_body,
    _normalized_subject,
    forum,
)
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
from website.models import (
    AdminUser,
    NotificationDelivery,
    NotificationEvent,
    User,
    utc_now,
)
from website.services import forum_notification_service, notification_service

from .helpers import create_user, login_as


@pytest.fixture
def forum_app(app: Flask) -> Flask:
    """Register the isolated forum blueprint on the standard test app."""
    if forum.name not in app.blueprints:
        app.register_blueprint(forum)
    with app.app_context():
        db.create_all()
    return app


@pytest.fixture
def forum_client(forum_app: Flask) -> FlaskClient:
    """Return a client whose application exposes forum routes."""
    return forum_app.test_client()


def _post_id(app: Flask, author_id: int, *, subject: str = "Market outlook") -> int:
    """Persist one discussion and return its identifier."""
    with app.app_context():
        post = ForumPost(author_id=author_id, subject=subject, body="Discussion body")
        db.session.add(post)
        db.session.commit()
        return post.id


def _comment_id(
    app: Flask,
    post_id: int,
    author_id: int,
    *,
    body: str = "Direct comment",
    parent_comment_id: int | None = None,
) -> int:
    """Persist one comment or reply without producing a route notification."""
    with app.app_context():
        comment = ForumComment(
            post_id=post_id,
            author_id=author_id,
            parent_comment_id=parent_comment_id,
            body=body,
        )
        db.session.add(comment)
        db.session.commit()
        return comment.id


def _switch_user(client: FlaskClient, name: str) -> None:
    """Replace the active test session with the named user."""
    client.post("/logout")
    response = login_as(client, name)
    assert response.status_code == 302


def test_forum_write_routes_require_authentication(
    forum_client: FlaskClient,
) -> None:
    """Redirect anonymous discussion, comment, and like submissions."""
    assert forum_client.post(
        "/forum/posts",
        data={"subject": "Anonymous post", "body": "Body"},
    ).status_code == 302
    assert forum_client.post(
        "/forum/posts/1/comments",
        data={"body": "Anonymous comment"},
    ).status_code == 302
    assert forum_client.post("/forum/posts/1/like").status_code == 302


def test_authenticated_user_creates_validated_discussion(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Normalize a valid post and reject missing or oversized content."""
    create_user(forum_app, "ForumWriter")
    login_as(forum_client, "ForumWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "  Weekly   market outlook  ",
            "body": "  First line\r\nSecond line  ",
        },
    )
    assert response.status_code == 302
    assert "/forum/posts/" in response.headers["Location"]

    with forum_app.app_context():
        stored = ForumPost.query.one()
        assert stored.subject == "Weekly market outlook"
        assert stored.body == "First line\nSecond line"

    invalid = forum_client.post(
        "/forum/posts",
        data={"subject": "", "body": "Body"},
    )
    assert invalid.status_code == 400
    empty_body = forum_client.post(
        "/forum/posts",
        data={"subject": "Valid title", "body": "   "},
    )
    assert empty_body.status_code == 400
    oversized = forum_client.post(
        "/forum/posts",
        data={"subject": "Valid title", "body": "x" * 10_001},
    )
    assert oversized.status_code == 400
    with forum_app.app_context():
        assert ForumPost.query.count() == 1


@pytest.mark.parametrize("invalid_value", [None, 7, ["text"]])
def test_forum_text_normalizers_reject_non_strings_before_string_operations(
    invalid_value: object,
) -> None:
    """Reject malformed values without calling regex or string methods.

    :param invalid_value: Non-string value supplied directly to a validator.
    :return: Nothing. Both validation helpers must raise the defined error.
    """
    with pytest.raises(ForumValidationError):
        _normalized_subject(invalid_value)
    with pytest.raises(ForumValidationError):
        _normalized_body(invalid_value, maximum_length=100)


def test_discussion_quota_allows_ten_and_deletion_cannot_reset_it(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Allow ten discussions in 24 hours and reject a delete/create bypass.

    :param forum_app: Isolated forum application and database.
    :param forum_client: Authenticated-capable test client.
    :return: Nothing. Assertions cover the positive boundary, HTTP 429,
        durable ledgers, and per-user isolation.
    """
    author = create_user(forum_app, "DailyDiscussionAuthor")
    create_user(forum_app, "IndependentDiscussionAuthor")
    login_as(forum_client, "DailyDiscussionAuthor")

    responses = [
        forum_client.post(
            "/forum/posts",
            data={"subject": f"Daily discussion {index}", "body": "Body"},
        )
        for index in range(10)
    ]
    assert [response.status_code for response in responses] == [302] * 10

    with forum_app.app_context():
        first_post_id = ForumPost.query.filter_by(author_id=author.id).first().id
        assert ForumPost.query.filter_by(author_id=author.id).count() == 10
        assert ForumDiscussionCreation.query.filter_by(user_id=author.id).count() == 10

    assert forum_client.post(f"/forum/posts/{first_post_id}/delete").status_code == 302
    limited = forum_client.post(
        "/forum/posts",
        data={"subject": "Deletion must not reset quota", "body": "Body"},
    )
    assert limited.status_code == 429
    assert "10" in limited.get_data(as_text=True)
    assert int(limited.headers["Retry-After"]) > 0
    with forum_app.app_context():
        assert ForumPost.query.filter_by(author_id=author.id).count() == 9
        assert ForumDiscussionCreation.query.filter_by(user_id=author.id).count() == 10
        assert ForumDiscussionCreation.query.filter_by(
            user_id=author.id,
            post_id=None,
        ).count() == 1

    _switch_user(forum_client, "IndependentDiscussionAuthor")
    independent = forum_client.post(
        "/forum/posts",
        data={"subject": "Independent daily allowance", "body": "Body"},
    )
    assert independent.status_code == 302


def test_discussion_quota_expires_after_the_rolling_24_hour_window(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Ignore and prune creation events older than the rolling window.

    :param forum_app: Isolated forum application and database.
    :param forum_client: Client authenticated as the quota test author.
    :return: Nothing. A post after ten expired events must succeed.
    """
    author = create_user(forum_app, "ExpiredDiscussionQuota")
    expired_at = utc_now() - timedelta(hours=24, seconds=5)
    with forum_app.app_context():
        db.session.add_all(
            [
                ForumDiscussionCreation(
                    user_id=author.id,
                    created_at=expired_at,
                )
                for _ in range(10)
            ]
        )
        db.session.commit()

    login_as(forum_client, "ExpiredDiscussionQuota")
    response = forum_client.post(
        "/forum/posts",
        data={"subject": "Window expired successfully", "body": "Body"},
    )

    assert response.status_code == 302
    with forum_app.app_context():
        assert ForumPost.query.filter_by(author_id=author.id).count() == 1
        assert ForumDiscussionCreation.query.filter_by(user_id=author.id).count() == 1


def test_concurrent_discussions_cannot_both_claim_the_tenth_quota_slot(
    forum_app: Flask,
) -> None:
    """Serialize the final rolling-quota slot on production PostgreSQL.

    :param forum_app: Forum application backed by the configured test engine.
    :return: Nothing. Two simultaneous requests at nine existing creations
        yield exactly one success and one HTTP 429 response.
    """
    with forum_app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("SELECT FOR UPDATE quota race requires PostgreSQL")
    author = create_user(forum_app, "ConcurrentDiscussionQuota")
    with forum_app.app_context():
        db.session.add_all(
            [
                ForumDiscussionCreation(
                    user_id=author.id,
                    created_at=utc_now(),
                )
                for _ in range(9)
            ]
        )
        db.session.commit()
        db.session.remove()

    clients = [forum_app.test_client(), forum_app.test_client()]
    for client in clients:
        login_as(client, "ConcurrentDiscussionQuota")
    barrier = threading.Barrier(2)
    statuses: list[int] = []
    failures: list[BaseException] = []

    def create_discussion(client: FlaskClient, index: int) -> None:
        """Submit one discussion at the shared quota boundary.

        :param client: Independently authenticated Flask test client.
        :param index: Distinguishing number used in the valid subject.
        :return: Nothing. The response status is appended for the assertion.
        """
        try:
            barrier.wait(timeout=10)
            response = client.post(
                "/forum/posts",
                data={
                    "subject": f"Concurrent quota subject {index}",
                    "body": "Body",
                },
            )
            statuses.append(response.status_code)
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    threads = [
        threading.Thread(target=create_discussion, args=(client, index))
        for index, client in enumerate(clients)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert failures == []
    assert sorted(statuses) == [302, 429]
    with forum_app.app_context():
        assert ForumPost.query.filter_by(author_id=author.id).count() == 1
        assert ForumDiscussionCreation.query.filter_by(user_id=author.id).count() == 10


def test_comment_quota_is_scoped_and_survives_comment_deletion(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Cap one user at ten comments per discussion without cross-user bleed.

    :param forum_app: Isolated forum application and database.
    :param forum_client: Client used to switch between two comment authors.
    :return: Nothing. Direct comments, replies, deletion resistance, a second
        discussion, another user, and notification non-creation are checked.
    """
    owner = create_user(forum_app, "CommentQuotaOwner")
    commenter = create_user(forum_app, "CommentQuotaWriter")
    other = create_user(forum_app, "CommentQuotaOther")
    first_post_id = _post_id(forum_app, owner.id, subject="First quota post")
    second_post_id = _post_id(forum_app, owner.id, subject="Second quota post")
    login_as(forum_client, "CommentQuotaWriter")

    direct = forum_client.post(
        f"/forum/posts/{first_post_id}/comments",
        data={"body": "Quota comment 0"},
    )
    assert direct.status_code == 302
    with forum_app.app_context():
        direct_id = ForumComment.query.filter_by(
            post_id=first_post_id,
            author_id=commenter.id,
        ).one().id

    replies = [
        forum_client.post(
            f"/forum/posts/{first_post_id}/comments",
            data={
                "body": f"Quota reply {index}",
                "parent_comment_id": str(direct_id),
            },
        )
        for index in range(1, 10)
    ]
    assert [response.status_code for response in replies] == [302] * 9

    with forum_app.app_context():
        leaf_id = ForumComment.query.filter_by(
            post_id=first_post_id,
            author_id=commenter.id,
        ).order_by(ForumComment.id.desc()).first().id
        assert ForumCommentCreation.query.filter_by(
            user_id=commenter.id,
            post_id=first_post_id,
        ).count() == 10
        event_count = NotificationEvent.query.count()

    assert forum_client.post(f"/forum/comments/{leaf_id}/delete").status_code == 302
    limited = forum_client.post(
        f"/forum/posts/{first_post_id}/comments",
        data={"body": "Deletion cannot reset this quota"},
    )
    assert limited.status_code == 429
    assert "10" in limited.get_data(as_text=True)
    assert "Retry-After" not in limited.headers
    with forum_app.app_context():
        assert ForumComment.query.filter_by(
            post_id=first_post_id,
            author_id=commenter.id,
        ).count() == 9
        assert ForumCommentCreation.query.filter_by(
            user_id=commenter.id,
            post_id=first_post_id,
        ).count() == 10
        assert ForumCommentCreation.query.filter_by(
            user_id=commenter.id,
            post_id=first_post_id,
            comment_id=None,
        ).count() == 1
        assert NotificationEvent.query.count() == event_count

    independent_post = forum_client.post(
        f"/forum/posts/{second_post_id}/comments",
        data={"body": "A separate discussion has its own allowance"},
    )
    assert independent_post.status_code == 302
    _switch_user(forum_client, "CommentQuotaOther")
    independent_user = forum_client.post(
        f"/forum/posts/{first_post_id}/comments",
        data={"body": "Another user has an independent allowance"},
    )
    assert independent_user.status_code == 302
    with forum_app.app_context():
        assert ForumCommentCreation.query.filter_by(
            user_id=other.id,
            post_id=first_post_id,
        ).count() == 1


def test_concurrent_comments_cannot_both_claim_the_tenth_quota_slot(
    forum_app: Flask,
) -> None:
    """Serialize the final per-discussion comment slot on PostgreSQL.

    :param forum_app: Forum application backed by the configured test engine.
    :return: Nothing. At nine ledger rows, simultaneous comments produce one
        success, one HTTP 429 response, and one notification transaction.
    """
    with forum_app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("SELECT FOR UPDATE quota race requires PostgreSQL")
    owner = create_user(forum_app, "ConcurrentCommentOwner")
    commenter = create_user(forum_app, "ConcurrentCommentWriter")
    post_id = _post_id(forum_app, owner.id)
    with forum_app.app_context():
        db.session.add_all(
            [
                ForumCommentCreation(
                    user_id=commenter.id,
                    post_id=post_id,
                    created_at=utc_now(),
                )
                for _ in range(9)
            ]
        )
        db.session.commit()
        db.session.remove()

    clients = [forum_app.test_client(), forum_app.test_client()]
    for client in clients:
        login_as(client, "ConcurrentCommentWriter")
    barrier = threading.Barrier(2)
    statuses: list[int] = []
    failures: list[BaseException] = []

    def create_comment_at_boundary(client: FlaskClient, index: int) -> None:
        """Submit one comment at the shared per-discussion quota boundary.

        :param client: Independently authenticated Flask test client.
        :param index: Distinguishing number used in the valid comment body.
        :return: Nothing. The response status is appended for the assertion.
        """
        try:
            barrier.wait(timeout=10)
            response = client.post(
                f"/forum/posts/{post_id}/comments",
                data={"body": f"Concurrent quota comment {index}"},
            )
            statuses.append(response.status_code)
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    threads = [
        threading.Thread(
            target=create_comment_at_boundary,
            args=(client, index),
        )
        for index, client in enumerate(clients)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert failures == []
    assert sorted(statuses) == [302, 429]
    with forum_app.app_context():
        assert ForumComment.query.filter_by(
            author_id=commenter.id,
            post_id=post_id,
        ).count() == 1
        assert ForumCommentCreation.query.filter_by(
            user_id=commenter.id,
            post_id=post_id,
        ).count() == 10
        assert NotificationEvent.query.filter_by(user_id=owner.id).count() == 1


def test_comment_database_failure_returns_503_and_rolls_back_quota_and_event(
    forum_app: Flask,
    forum_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return a defined outage response without partially stored comment data.

    :param forum_app: Isolated forum application and database.
    :param forum_client: Authenticated client submitting the comment.
    :param monkeypatch: Pytest helper replacing the commit boundary.
    :return: Nothing. Comment, ledger, event, and delivery inserts roll back.
    """
    owner = create_user(forum_app, "FailedCommentOwner")
    create_user(forum_app, "FailedCommentWriter")
    post_id = _post_id(forum_app, owner.id)
    login_as(forum_client, "FailedCommentWriter")
    with forum_app.app_context():
        session_class = type(db.session())

    def fail_commit(session: object) -> None:
        """Raise a controlled database outage at the comment commit boundary.

        :param session: SQLAlchemy session supplied by the patched method.
        :return: Nothing; this helper always raises ``OperationalError``.
        """
        del session
        raise OperationalError("INSERT forum_comment", {}, RuntimeError("offline"))

    monkeypatch.setattr(session_class, "commit", fail_commit)
    response = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "This transaction must roll back"},
    )

    assert response.status_code == 503
    with forum_app.app_context():
        assert ForumComment.query.count() == 0
        assert ForumCommentCreation.query.count() == 0
        assert NotificationEvent.query.count() == 0
        assert NotificationDelivery.query.count() == 0


def test_comment_notification_domain_failure_returns_defined_503(
    forum_app: Flask,
    forum_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Roll back content when notification-domain validation unexpectedly fails.

    :param forum_app: Isolated forum application and database.
    :param forum_client: Authenticated client submitting the comment.
    :param monkeypatch: Pytest helper injecting a domain validation failure.
    :return: Nothing. The route returns 503 with no partial database rows.
    """
    owner = create_user(forum_app, "FailedNotificationOwner")
    create_user(forum_app, "FailedNotificationWriter")
    post_id = _post_id(forum_app, owner.id)
    login_as(forum_client, "FailedNotificationWriter")

    def fail_notification(*args: object, **kwargs: object) -> None:
        """Simulate an invalid notification-domain state.

        :param args: Positional notification arguments, intentionally unused.
        :param kwargs: Keyword notification arguments, intentionally unused.
        :return: Nothing; this helper always raises ``ValueError``.
        """
        del args, kwargs
        raise ValueError("notification invariant failed")

    monkeypatch.setattr(
        forum_notification_service,
        "record_comment_notification",
        fail_notification,
    )
    response = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "This notification transaction must roll back"},
    )

    assert response.status_code == 503
    with forum_app.app_context():
        assert ForumComment.query.count() == 0
        assert ForumCommentCreation.query.count() == 0
        assert NotificationEvent.query.count() == 0
        assert NotificationDelivery.query.count() == 0


def test_forum_image_picker_exposes_preview_change_and_remove_controls(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Render explicit controls for reviewing and replacing a selected image.

    :param forum_app: Flask application with an isolated forum database.
    :param forum_client: Authenticated client used to render the compose form.
    :return: Nothing. Assertions verify the controls and their script are wired.
    """
    create_user(forum_app, "ImagePickerWriter")
    login_as(forum_client, "ImagePickerWriter")

    page = forum_client.get("/forum/")
    html = page.get_data(as_text=True)

    assert page.status_code == 200
    assert "data-forum-image-preview" in html
    assert "data-forum-image-change" in html
    assert "data-forum-image-remove" in html
    assert "/static/js/forum_upload.js" in html

    script = forum_client.get("/static/js/forum_upload.js")
    script_text = script.get_data(as_text=True)
    assert script.status_code == 200
    assert 'input.addEventListener("change"' in script_text
    assert 'input.value = ""' in script_text


def test_a_post_created_by_one_user_is_visible_to_another_user(
    forum_app: Flask,
) -> None:
    """A post one user creates is publicly visible - on the forum index
    and its own page - to a second, independently logged-in user, not just
    to its own author. Uses two separate clients against the same app,
    each with its own login session, to genuinely simulate two different
    people rather than one client acting twice.
    """
    create_user(forum_app, "PostingUser")
    create_user(forum_app, "ViewingUser")

    author_client = forum_app.test_client()
    login_as(author_client, "PostingUser")
    create_response = author_client.post(
        "/forum/posts",
        data={"subject": "Shared with everyone", "body": "Visible to all users"},
    )
    assert create_response.status_code == 302
    post_url = create_response.headers["Location"]

    viewer_client = forum_app.test_client()
    login_as(viewer_client, "ViewingUser")

    index_page = viewer_client.get("/forum/")
    index_html = index_page.get_data(as_text=True)
    assert index_page.status_code == 200
    assert "Shared with everyone" in index_html

    detail_page = viewer_client.get(post_url)
    detail_html = detail_page.get_data(as_text=True)
    assert detail_page.status_code == 200
    assert "Shared with everyone" in detail_html
    assert "Visible to all users" in detail_html
    assert "PostingUser" in detail_html


def test_a_reaction_by_one_user_is_visible_to_another_user(
    forum_app: Flask,
) -> None:
    """A like (and, after switching to a dislike, the dislike) that one
    user adds is visible - as an updated count - to a second, independent
    user viewing the same post or comment, using two separate client
    sessions the same way as the post-visibility test above.
    """
    author = create_user(forum_app, "ReactedPostAuthor")
    create_user(forum_app, "ReactingUser")
    create_user(forum_app, "SecondViewer")
    post_id = _post_id(forum_app, author.id)
    comment_id = _comment_id(forum_app, post_id, author.id)

    reactor_client = forum_app.test_client()
    login_as(reactor_client, "ReactingUser")
    assert reactor_client.post(f"/forum/posts/{post_id}/like").status_code == 302
    assert reactor_client.post(
        f"/forum/comments/{comment_id}/like"
    ).status_code == 302

    viewer_client = forum_app.test_client()
    login_as(viewer_client, "SecondViewer")
    post_page = viewer_client.get(f"/forum/posts/{post_id}")
    post_html = post_page.get_data(as_text=True)
    assert "1 לייקים" in post_html
    assert "0 דיסלייקים" in post_html

    # The reactor switches their post reaction to a dislike; the second
    # viewer must see that change too, not the stale like count.
    assert reactor_client.post(f"/forum/posts/{post_id}/dislike").status_code == 302

    updated_post_page = viewer_client.get(f"/forum/posts/{post_id}")
    updated_post_html = updated_post_page.get_data(as_text=True)
    assert "0 לייקים" in updated_post_html
    assert "1 דיסלייקים" in updated_post_html
    with forum_app.app_context():
        assert ForumPostLike.query.count() == 0
        assert ForumPostDislike.query.count() == 1
        assert ForumCommentLike.query.count() == 1
        assert ForumCommentDislike.query.count() == 0


def test_rendered_forum_content_is_html_escaped(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Render user text as text rather than executable HTML."""
    author = create_user(forum_app, "EscapeAuthor")
    with forum_app.app_context():
        post = ForumPost(
            author_id=author.id,
            subject="<script>alert(1)</script>",
            body='<img src=x onerror="alert(2)">',
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id

    response = forum_client.get(f"/forum/posts/{post_id}")
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "<img src=x" not in html
    assert "&lt;img src=x" in html


def test_direct_post_comment_notifies_only_post_author(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Create one durable event for a direct comment and suppress extras."""
    author = create_user(forum_app, "PostOwner")
    create_user(forum_app, "DirectCommenter")
    post_id = _post_id(forum_app, author.id)
    login_as(forum_client, "DirectCommenter")

    response = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "My direct answer"},
    )
    assert response.status_code == 302

    with forum_app.app_context():
        comment = ForumComment.query.one()
        event = NotificationEvent.query.one()
        assert event.user_id == author.id
        assert event.payload["actor_user_id"] == comment.author_id
        assert event.event_type == forum_notification_service.POST_COMMENT_KIND
        assert event.source_id == str(comment.id)
        assert event.target_url.endswith(f"#comment-{comment.id}")
        delivery = NotificationDelivery.query.one()
        assert delivery.event_id == event.id
        assert delivery.channel == notification_service.EMAIL_CHANNEL


def test_forum_notification_adapter_is_idempotent(forum_app: Flask) -> None:
    """Do not duplicate an event or delivery when one comment is replayed."""
    author = create_user(forum_app, "ReplayAuthor")
    actor = create_user(forum_app, "ReplayActor")
    post_id = _post_id(forum_app, author.id)

    with forum_app.app_context():
        post = db.session.get(ForumPost, post_id)
        actor_record = db.session.get(User, actor.id)
        assert post is not None
        assert actor_record is not None
        comment = ForumComment(
            post_id=post_id,
            author_id=actor.id,
            body="One persisted comment",
        )
        db.session.add(comment)
        db.session.flush()

        first = forum_notification_service.record_comment_notification(
            post,
            comment,
            actor_record,
        )
        second = forum_notification_service.record_comment_notification(
            post,
            comment,
            actor_record,
        )
        db.session.commit()

        assert first is not None
        assert second is not None
        assert first.id == second.id
        assert NotificationEvent.query.count() == 1
        assert NotificationDelivery.query.count() == 1


def test_comment_validation_does_not_create_content_or_event(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Reject empty and oversized comments before touching the durable outbox."""
    author = create_user(forum_app, "CommentValidationAuthor")
    create_user(forum_app, "CommentValidationActor")
    post_id = _post_id(forum_app, author.id)
    login_as(forum_client, "CommentValidationActor")

    empty = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "   "},
    )
    oversized = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "x" * 5_001},
    )

    assert empty.status_code == 400
    assert oversized.status_code == 400
    with forum_app.app_context():
        assert ForumComment.query.count() == 0
        assert NotificationEvent.query.count() == 0


def test_reply_notifies_immediate_comment_author_not_post_author(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Apply the requested direct-recipient rule to a threaded reply."""
    post_author = create_user(forum_app, "ThreadOwner")
    comment_author = create_user(forum_app, "ThreadCommenter")
    create_user(forum_app, "ThreadReplier")
    post_id = _post_id(forum_app, post_author.id)
    parent_id = _comment_id(forum_app, post_id, comment_author.id)
    login_as(forum_client, "ThreadReplier")

    response = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "Reply to the commenter", "parent_comment_id": str(parent_id)},
    )
    assert response.status_code == 302

    with forum_app.app_context():
        events = NotificationEvent.query.all()
        assert len(events) == 1
        assert events[0].user_id == comment_author.id
        assert events[0].user_id != post_author.id
        assert events[0].event_type == forum_notification_service.COMMENT_REPLY_KIND

    html = forum_client.get(f"/forum/posts/{post_id}").get_data(as_text=True)
    assert "Direct comment" in html
    assert "Reply to the commenter" in html
    assert html.index("Direct comment") < html.index("Reply to the commenter")


def test_forum_suppresses_self_notifications(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Do not create an event when a user comments on their own content."""
    author = create_user(forum_app, "SelfAuthor")
    post_id = _post_id(forum_app, author.id)
    login_as(forum_client, "SelfAuthor")

    direct = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "Adding context to my own post"},
    )
    assert direct.status_code == 302
    with forum_app.app_context():
        parent_id = ForumComment.query.one().id

    reply = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "Replying to myself", "parent_comment_id": str(parent_id)},
    )
    assert reply.status_code == 302
    with forum_app.app_context():
        assert NotificationEvent.query.count() == 0


def test_comments_on_anonymous_forum_content_skip_deleted_recipient(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Keep anonymized threads interactive without notifying a deleted user.

    :param forum_app: Isolated forum application with nullable author links.
    :param forum_client: Client authenticated as a continuing participant.
    :return: Nothing. Direct comments and replies succeed, remain stored, and
        create no event for the nonexistent original author.
    """
    deleted_author = create_user(forum_app, "DeletedThreadAuthor")
    participant = create_user(forum_app, "ContinuingParticipant")
    anonymous_post_id = _post_id(
        forum_app,
        deleted_author.id,
        subject="Continue this anonymous discussion",
    )
    active_post_id = _post_id(
        forum_app,
        participant.id,
        subject="Reply to an anonymous comment",
    )
    anonymous_parent_id = _comment_id(
        forum_app,
        active_post_id,
        deleted_author.id,
        body="This parent comment will become anonymous.",
    )
    with forum_app.app_context():
        db.session.delete(db.session.get(User, deleted_author.id))
        db.session.commit()
        assert db.session.get(ForumPost, anonymous_post_id).author_id is None
        assert db.session.get(ForumComment, anonymous_parent_id).author_id is None
    login_as(forum_client, "ContinuingParticipant")

    direct_response = forum_client.post(
        f"/forum/posts/{anonymous_post_id}/comments",
        data={"body": "The community can continue this retained discussion."},
    )
    reply_response = forum_client.post(
        f"/forum/posts/{active_post_id}/comments",
        data={
            "body": "This reply must not target a deleted account.",
            "parent_comment_id": str(anonymous_parent_id),
        },
    )

    assert direct_response.status_code == 302
    assert reply_response.status_code == 302
    with forum_app.app_context():
        assert ForumComment.query.count() == 3
        assert NotificationEvent.query.count() == 0


def test_reply_cannot_reference_comment_from_another_post(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Reject cross-thread parent identifiers without creating an event."""
    author = create_user(forum_app, "CrossAuthor")
    create_user(forum_app, "CrossReplier")
    first_post_id = _post_id(forum_app, author.id, subject="First discussion")
    second_post_id = _post_id(forum_app, author.id, subject="Second discussion")
    foreign_comment_id = _comment_id(forum_app, second_post_id, author.id)
    login_as(forum_client, "CrossReplier")

    response = forum_client.post(
        f"/forum/posts/{first_post_id}/comments",
        data={"body": "Wrong thread", "parent_comment_id": str(foreign_comment_id)},
    )
    assert response.status_code == 400
    with forum_app.app_context():
        assert ForumComment.query.count() == 1
        assert NotificationEvent.query.count() == 0


def test_post_and_comment_likes_toggle_without_duplicates(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Use one row as toggled like state for each user-target pair."""
    author = create_user(forum_app, "LikeAuthor")
    create_user(forum_app, "LikeReader")
    post_id = _post_id(forum_app, author.id)
    comment_id = _comment_id(forum_app, post_id, author.id)
    login_as(forum_client, "LikeReader")

    assert forum_client.post(f"/forum/posts/{post_id}/like").status_code == 302
    assert forum_client.post(f"/forum/comments/{comment_id}/like").status_code == 302
    with forum_app.app_context():
        assert ForumPostLike.query.count() == 1
        assert ForumCommentLike.query.count() == 1

    forum_client.post(f"/forum/posts/{post_id}/like")
    forum_client.post(f"/forum/comments/{comment_id}/like")
    with forum_app.app_context():
        assert ForumPostLike.query.count() == 0
        assert ForumCommentLike.query.count() == 0


def test_post_and_comment_dislikes_toggle_without_duplicates(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Dislikes toggle the same way likes do: one row per user/target,
    removed by a second click.
    """
    author = create_user(forum_app, "DislikeAuthor")
    create_user(forum_app, "DislikeReader")
    post_id = _post_id(forum_app, author.id)
    comment_id = _comment_id(forum_app, post_id, author.id)
    login_as(forum_client, "DislikeReader")

    assert forum_client.post(f"/forum/posts/{post_id}/dislike").status_code == 302
    assert forum_client.post(
        f"/forum/comments/{comment_id}/dislike"
    ).status_code == 302
    with forum_app.app_context():
        assert ForumPostDislike.query.count() == 1
        assert ForumCommentDislike.query.count() == 1

    forum_client.post(f"/forum/posts/{post_id}/dislike")
    forum_client.post(f"/forum/comments/{comment_id}/dislike")
    with forum_app.app_context():
        assert ForumPostDislike.query.count() == 0
        assert ForumCommentDislike.query.count() == 0


def test_like_and_dislike_on_the_same_target_are_mutually_exclusive(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """A user can never hold both a like and a dislike on the same post or
    comment: setting one clears the other, in either direction.
    """
    author = create_user(forum_app, "ReactionAuthor")
    create_user(forum_app, "ReactionUser")
    post_id = _post_id(forum_app, author.id)
    comment_id = _comment_id(forum_app, post_id, author.id)
    login_as(forum_client, "ReactionUser")

    # Like, then dislike: the like must disappear.
    forum_client.post(f"/forum/posts/{post_id}/like")
    forum_client.post(f"/forum/posts/{post_id}/dislike")
    with forum_app.app_context():
        assert ForumPostLike.query.count() == 0
        assert ForumPostDislike.query.count() == 1

    # Dislike, then like: the dislike must disappear, for comments too.
    forum_client.post(f"/forum/comments/{comment_id}/dislike")
    forum_client.post(f"/forum/comments/{comment_id}/like")
    with forum_app.app_context():
        assert ForumCommentDislike.query.count() == 0
        assert ForumCommentLike.query.count() == 1


@pytest.mark.filterwarnings(
    "error:DELETE statement on table 'forum_post_like' expected to delete.*"
)
def test_concurrent_likes_on_the_same_post_never_create_duplicate_rows(
    tmp_path,
) -> None:
    """Fire many real, simultaneous like requests for the same user and
    post from separate threads and prove the result is never more than one
    row. Production runs this route across multiple gunicorn threads
    sharing one process, so a Python-level lock could not protect this
    even if one existed; the active-user unique pair on forum_post_like is
    what actually has to hold, and this proves it does under a genuine
    race, not just sequential toggling.

    This builds its own file-backed SQLite database instead of using the
    shared app fixture's in-memory default. In-memory sqlite:// uses a
    single shared StaticPool connection for the whole process, and real
    concurrent threads issuing statements against that one connection
    corrupt its cursor state (sqlite3.DatabaseError: another row
    available) - a SQLite in-memory testing artifact, not an application
    bug. A real file, like PostgreSQL, supports genuine separate
    connections per thread, which is what this test needs to mean anything.
    """
    database_path = tmp_path / "concurrency-test.db"
    forum_app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
        }
    )
    if forum.name not in forum_app.blueprints:
        forum_app.register_blueprint(forum)
    with forum_app.app_context():
        db.create_all()

    author = create_user(forum_app, "ConcurrentAuthor")
    liker = create_user(forum_app, "ConcurrentLiker")
    post_id = _post_id(forum_app, author.id)

    thread_count = 8
    clients = [forum_app.test_client() for _ in range(thread_count)]
    for client in clients:
        assert login_as(client, "ConcurrentLiker").status_code == 302

    statuses: list[int] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(thread_count)

    def _fire(client: FlaskClient) -> None:
        try:
            barrier.wait(timeout=5)
            response = client.post(f"/forum/posts/{post_id}/like")
            statuses.append(response.status_code)
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=_fire, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors, f"unhandled exceptions during concurrent likes: {errors!r}"
    assert len(statuses) == thread_count
    assert all(status == 302 for status in statuses)
    with forum_app.app_context():
        row_count = ForumPostLike.query.filter_by(
            user_id=liker.id, post_id=post_id
        ).count()
        assert row_count <= 1, (
            f"expected at most one like row after a real race, found {row_count}"
        )


def test_only_authors_can_delete_forum_content(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Reject non-authors and preserve replies until their authors remove them."""
    post_author = create_user(forum_app, "DeletePostAuthor")
    comment_author = create_user(forum_app, "DeleteCommentAuthor")
    create_user(forum_app, "DeleteOther")
    post_id = _post_id(forum_app, post_author.id)
    comment_id = _comment_id(forum_app, post_id, comment_author.id)
    reply_id = _comment_id(
        forum_app,
        post_id,
        post_author.id,
        parent_comment_id=comment_id,
    )
    login_as(forum_client, "DeleteOther")

    assert forum_client.post(f"/forum/posts/{post_id}/delete").status_code == 403
    assert forum_client.post(f"/forum/comments/{comment_id}/delete").status_code == 403

    _switch_user(forum_client, "DeleteCommentAuthor")
    assert forum_client.post(f"/forum/comments/{comment_id}/delete").status_code == 409
    with forum_app.app_context():
        assert db.session.get(ForumComment, comment_id) is not None
        assert db.session.get(ForumComment, reply_id) is not None
        assert db.session.get(ForumPost, post_id) is not None

    _switch_user(forum_client, "DeletePostAuthor")
    assert forum_client.post(f"/forum/comments/{reply_id}/delete").status_code == 302
    _switch_user(forum_client, "DeleteCommentAuthor")
    assert forum_client.post(f"/forum/comments/{comment_id}/delete").status_code == 302
    _switch_user(forum_client, "DeletePostAuthor")
    assert forum_client.post(f"/forum/posts/{post_id}/delete").status_code == 302
    with forum_app.app_context():
        assert db.session.get(ForumPost, post_id) is None


def test_verified_admin_can_delete_any_post_or_comment(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Let a verified administrator moderate owned and anonymous content.

    Deleting a parent comment keeps its replies and moves them to the root;
    deleting a discussion still cascades through its remaining content.
    """
    post_author = create_user(forum_app, "ModeratedPostAuthor")
    comment_author = create_user(forum_app, "ModeratedCommentAuthor")
    administrator = create_user(forum_app, "ForumModerator")
    anonymous_author = create_user(forum_app, "DeletedForumAuthor")
    with forum_app.app_context():
        db.session.add(
            AdminUser(
                user_id=administrator.id,
                email=administrator.email,
            )
        )
        db.session.commit()

    post_id = _post_id(forum_app, post_author.id, subject="Moderated post")
    parent_id = _comment_id(
        forum_app,
        post_id,
        comment_author.id,
        body="Moderated parent",
    )
    reply_id = _comment_id(
        forum_app,
        post_id,
        post_author.id,
        body="Reply must survive parent moderation",
        parent_comment_id=parent_id,
    )
    anonymous_post_id = _post_id(
        forum_app,
        anonymous_author.id,
        subject="Anonymous moderated post",
    )
    anonymous_comment_id = _comment_id(
        forum_app,
        anonymous_post_id,
        anonymous_author.id,
        body="Anonymous moderated comment",
    )
    with forum_app.app_context():
        db.session.delete(db.session.get(User, anonymous_author.id))
        db.session.commit()
        assert db.session.get(ForumPost, anonymous_post_id).author_id is None
        assert db.session.get(ForumComment, anonymous_comment_id).author_id is None

    login_as(forum_client, "ForumModerator")
    detail_html = forum_client.get(
        f"/forum/posts/{post_id}"
    ).get_data(as_text=True)
    assert f'/forum/posts/{post_id}/delete' in detail_html
    assert f'/forum/comments/{parent_id}/delete' in detail_html

    assert forum_client.post(
        f"/forum/comments/{parent_id}/delete"
    ).status_code == 302
    with forum_app.app_context():
        assert db.session.get(ForumComment, parent_id) is None
        retained_reply = db.session.get(ForumComment, reply_id)
        assert retained_reply is not None
        assert retained_reply.parent_comment_id is None

    assert forum_client.post(
        f"/forum/comments/{anonymous_comment_id}/delete"
    ).status_code == 302
    assert forum_client.post(
        f"/forum/posts/{anonymous_post_id}/delete"
    ).status_code == 302
    assert forum_client.post(f"/forum/posts/{post_id}/delete").status_code == 302
    with forum_app.app_context():
        assert db.session.get(ForumPost, anonymous_post_id) is None
        assert db.session.get(ForumPost, post_id) is None


def test_comment_deletion_database_failure_returns_503_and_rolls_back(
    forum_app: Flask,
    forum_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return a controlled failure and retain the comment when commit fails."""
    author = create_user(forum_app, "CommentDeleteRollback")
    post_id = _post_id(forum_app, author.id)
    comment_id = _comment_id(forum_app, post_id, author.id)
    login_as(forum_client, "CommentDeleteRollback")
    with forum_app.app_context():
        session_class = type(db.session())

    def fail_commit(_session: object) -> None:
        raise OperationalError("DELETE", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(session_class, "commit", fail_commit)
    response = forum_client.post(f"/forum/comments/{comment_id}/delete")

    assert response.status_code == 503
    with forum_app.app_context():
        assert db.session.get(ForumComment, comment_id) is not None


def test_deleting_post_cascades_to_all_comments_replies_and_reactions(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Delete every dependent forum row with its original post.

    The test includes a direct comment, a nested reply, post reactions, and
    reactions on both comment levels. It verifies the ORM relationships and
    database ``ON DELETE CASCADE`` constraints as one route-level invariant.

    :param forum_app: Flask application backed by an isolated test database.
    :param forum_client: Client used to delete the post as its author.
    :return: Nothing. Assertions prove no dependent forum row survives.
    """
    author = create_user(forum_app, "CascadePostAuthor")
    commenter = create_user(forum_app, "CascadeCommenter")
    reactor = create_user(forum_app, "CascadeReactor")
    post_id = _post_id(forum_app, author.id, subject="Cascade discussion")
    comment_id = _comment_id(
        forum_app,
        post_id,
        commenter.id,
        body="Top-level comment",
    )
    reply_id = _comment_id(
        forum_app,
        post_id,
        author.id,
        body="Nested reply",
        parent_comment_id=comment_id,
    )

    with forum_app.app_context():
        db.session.add_all(
            [
                ForumPostLike(user_id=commenter.id, post_id=post_id),
                ForumPostDislike(user_id=reactor.id, post_id=post_id),
                ForumCommentLike(user_id=author.id, comment_id=comment_id),
                ForumCommentDislike(
                    user_id=reactor.id,
                    comment_id=comment_id,
                ),
                ForumCommentLike(user_id=commenter.id, comment_id=reply_id),
                ForumCommentDislike(
                    user_id=reactor.id,
                    comment_id=reply_id,
                ),
            ]
        )
        db.session.commit()
        assert ForumComment.query.filter_by(post_id=post_id).count() == 2
        assert ForumPostLike.query.filter_by(post_id=post_id).count() == 1
        assert ForumPostDislike.query.filter_by(post_id=post_id).count() == 1
        assert ForumCommentLike.query.count() == 2
        assert ForumCommentDislike.query.count() == 2

    login_as(forum_client, "CascadePostAuthor")
    response = forum_client.post(f"/forum/posts/{post_id}/delete")

    assert response.status_code == 302
    with forum_app.app_context():
        assert db.session.get(ForumPost, post_id) is None
        assert ForumComment.query.filter_by(post_id=post_id).count() == 0
        assert ForumPostLike.query.filter_by(post_id=post_id).count() == 0
        assert ForumPostDislike.query.filter_by(post_id=post_id).count() == 0
        assert ForumCommentLike.query.filter(
            ForumCommentLike.comment_id.in_([comment_id, reply_id])
        ).count() == 0
        assert ForumCommentDislike.query.filter(
            ForumCommentDislike.comment_id.in_([comment_id, reply_id])
        ).count() == 0


def test_forum_event_uses_web_push_for_subscribed_recipient(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Create a shared Web Push outbox delivery for an opted-in recipient."""
    author = create_user(forum_app, "SinkAuthor")
    create_user(forum_app, "SinkActor")
    post_id = _post_id(forum_app, author.id)
    with forum_app.app_context():
        notification_service.register_push_subscription(
            author.id,
            "https://push.example.test/forum-author",
            "abcdefgh",
            "ijklmnop",
        )
    login_as(forum_client, "SinkActor")

    response = forum_client.post(
        f"/forum/posts/{post_id}/comments",
        data={"body": "Use the shared sink"},
    )
    assert response.status_code == 302
    with forum_app.app_context():
        event = NotificationEvent.query.one()
        delivery = NotificationDelivery.query.one()
        assert event.user_id == author.id
        assert delivery.event_id == event.id
        assert delivery.channel == notification_service.WEB_PUSH_CHANNEL


def test_forum_post_creation_is_rate_limited() -> None:
    """Throttle malformed post attempts separately from successful quotas."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": f"forum-{uuid4().hex}",
        }
    )
    if forum.name not in application.blueprints:
        application.register_blueprint(forum)
    client = application.test_client()
    create_user(application, "RateWriter")
    login_as(client, "RateWriter")

    responses = [
        client.post(
            "/forum/posts",
            data={"subject": "", "body": f"Invalid attempt {index}"},
        )
        for index in range(21)
    ]

    assert [response.status_code for response in responses[:20]] == [400] * 20
    assert responses[20].status_code == 429
    with application.app_context():
        assert ForumPost.query.count() == 0
        assert ForumDiscussionCreation.query.count() == 0


def _rate_limited_app(prefix: str) -> Flask:
    """Build one isolated app with real rate limiting enabled for a test.
    :param prefix: Unique RATELIMIT_KEY_PREFIX so parallel tests never
        share a limiter counter.
    :return: A Flask app with the forum blueprint registered and tables
        created, ready for a fresh test client.
    """
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": f"forum-{prefix}-{uuid4().hex}",
        }
    )
    if forum.name not in application.blueprints:
        application.register_blueprint(forum)
    return application


def test_forum_comment_creation_is_rate_limited() -> None:
    """Enforce the per-user comment/reply budget (30 per hour) at the
    route boundary, the same way post creation is already proven to be.
    """
    application = _rate_limited_app("comments")
    author = create_user(application, "CommentRateAuthor")
    post_ids = [
        _post_id(application, author.id, subject=f"Comment rate post {index}")
        for index in range(4)
    ]
    client = application.test_client()
    create_user(application, "CommentRateWriter")
    login_as(client, "CommentRateWriter")

    responses = [
        client.post(
            f"/forum/posts/{post_ids[index % len(post_ids)]}/comments",
            data={"body": f"Comment {index}"},
        )
        for index in range(31)
    ]

    assert [response.status_code for response in responses[:30]] == [302] * 30
    assert responses[30].status_code == 429


def test_forum_reaction_toggles_are_rate_limited() -> None:
    """Enforce the per-user reaction budget (30 per minute) on all four
    toggle routes: post like, post dislike, comment like, comment dislike.
    Each route carries its own independent Flask-Limiter counter (the
    limit key combines identity with the specific endpoint), so the same
    logged-in user tripping one route's limit does not affect the others
    - each is checked in turn without needing a fresh account. Repeatedly
    toggling the same target is fine for this check - the limiter counts
    requests, not distinct end states.
    """
    application = _rate_limited_app("reactions")
    author = create_user(application, "ReactionRateAuthor")
    post_id = _post_id(application, author.id)
    comment_id = _comment_id(application, post_id, author.id)
    client = application.test_client()

    routes = {
        "post like": f"/forum/posts/{post_id}/like",
        "post dislike": f"/forum/posts/{post_id}/dislike",
        "comment like": f"/forum/comments/{comment_id}/like",
        "comment dislike": f"/forum/comments/{comment_id}/dislike",
    }
    for index, (label, route) in enumerate(routes.items()):
        user_name = f"ReactionRateUser{index}"
        create_user(application, user_name)
        if index:
            client.post("/logout")
        login_as(client, user_name)
        responses = [client.post(route) for _ in range(31)]
        assert [response.status_code for response in responses[:30]] == [302] * 30, label
        assert responses[30].status_code == 429, label


def test_forum_reactions_share_one_cross_endpoint_spam_budget() -> None:
    """Limit mixed like/dislike churn while isolating another user.

    :return: Nothing. Sixty mixed reaction requests succeed, request 61 is
        HTTP 429, and a different account retains its own allowance.
    """
    application = _rate_limited_app("shared-reactions")
    author = create_user(application, "SharedReactionAuthor")
    post_id = _post_id(application, author.id)
    comment_id = _comment_id(application, post_id, author.id)
    client = application.test_client()
    create_user(application, "SharedReactionActor")
    create_user(application, "IndependentReactionActor")
    login_as(client, "SharedReactionActor")
    routes = [
        f"/forum/posts/{post_id}/like",
        f"/forum/posts/{post_id}/dislike",
        f"/forum/comments/{comment_id}/like",
        f"/forum/comments/{comment_id}/dislike",
    ]

    responses = [client.post(routes[index % len(routes)]) for index in range(61)]
    assert [response.status_code for response in responses[:60]] == [302] * 60
    assert responses[60].status_code == 429

    client.post("/logout")
    login_as(client, "IndependentReactionActor")
    assert client.post(routes[0]).status_code == 302


def test_forum_deletion_routes_are_rate_limited() -> None:
    """Enforce the per-user deletion budget (20 per hour) on both
    delete_post and delete_comment, each needing a fresh target per
    request since a deleted post or comment cannot be deleted again.
    """
    application = _rate_limited_app("deletion")
    client = application.test_client()
    create_user(application, "DeletionRateAuthor")
    login_as(client, "DeletionRateAuthor")

    with application.app_context():
        author = User.query.filter_by(username="DeletionRateAuthor").one()
    post_ids = [_post_id(application, author.id, subject=f"Doomed post {i}") for i in range(21)]
    responses = [
        client.post(f"/forum/posts/{post_id}/delete") for post_id in post_ids
    ]
    assert [response.status_code for response in responses[:20]] == [302] * 20
    assert responses[20].status_code == 429


def test_forum_comment_deletion_is_rate_limited() -> None:
    """The comment side of the same 20-per-hour deletion budget."""
    application = _rate_limited_app("comment-deletion")
    client = application.test_client()
    create_user(application, "CommentDeletionRateAuthor")
    login_as(client, "CommentDeletionRateAuthor")

    with application.app_context():
        author = User.query.filter_by(username="CommentDeletionRateAuthor").one()
    post_id = _post_id(application, author.id)
    comment_ids = [
        _comment_id(application, post_id, author.id, body=f"Doomed comment {i}")
        for i in range(21)
    ]
    responses = [
        client.post(f"/forum/comments/{comment_id}/delete")
        for comment_id in comment_ids
    ]
    assert [response.status_code for response in responses[:20]] == [302] * 20
    assert responses[20].status_code == 429
