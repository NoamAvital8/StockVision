"""Account self-deletion, anonymized support retention, and failure coverage."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import SQLAlchemyError

from website import create_app, db
from website.forum_models import (
    ForumComment,
    ForumCommentDislike,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from website.models import (
    AdminUser,
    BugReport,
    ManagedSymbol,
    NotificationEvent,
    User,
    Watchlist,
)

from .helpers import (
    DEFAULT_PASSWORD,
    create_user,
    login_as,
    registration_data,
)


def test_account_page_requires_login_and_explains_permanent_deletion(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Expose account deletion only to an authenticated account owner.

    :param app: Isolated application used to persist the test account.
    :param client: Browser-like client used before and after authentication.
    :return: Nothing. Login protection, privacy headers, and warning text are
        asserted.
    """
    assert client.get("/account").status_code == 302
    create_user(app, "AccountPage")
    login_as(client, "AccountPage")

    response = client.get("/account")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert "מחיקת החשבון לצמיתות" in html
    assert "AccountPage" in html
    assert "הלייקים והדיסלייקים" in html
    assert "משתמש שנמחק" in html


@pytest.mark.parametrize(
    ("form_data", "expected_status"),
    [
        (
            {"password": "WrongPassword1!", "confirm_username": "DeleteInvalid"},
            403,
        ),
        (
            {"password": DEFAULT_PASSWORD, "confirm_username": "WrongUsername"},
            400,
        ),
        (
            {
                "password": (BytesIO(b"not text"), "password.txt"),
                "confirm_username": "DeleteInvalid",
            },
            400,
        ),
    ],
)
def test_invalid_account_deletion_returns_defined_status_and_preserves_user(
    app: Flask,
    client: FlaskClient,
    form_data: dict[str, object],
    expected_status: int,
) -> None:
    """Reject invalid reauthentication without partially deleting anything.

    :param app: Isolated application containing the account.
    :param client: Authenticated browser-like client.
    :param form_data: Invalid password, confirmation, or uploaded-file input.
    :param expected_status: Defined 400 or 403 response for the invalid case.
    :return: Nothing. The account remains usable after every rejection.
    """
    user = create_user(app, "DeleteInvalid")
    login_as(client, "DeleteInvalid")

    response = client.post("/account/delete", data=form_data)

    assert response.status_code == expected_status
    with app.app_context():
        assert db.session.get(User, user.id) is not None
    assert client.get("/account").status_code == 200


def test_final_administrator_cannot_delete_the_only_admin_account(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Prevent self-deletion from leaving the site with no administrator.

    :param app: Isolated application containing one administrator.
    :param client: Client authenticated as that administrator.
    :return: Nothing. HTTP 409 is returned and both records remain intact.
    """
    administrator = create_user(app, "OnlyDeleteAdmin")
    with app.app_context():
        db.session.add(
            AdminUser(
                user_id=administrator.id,
                email=administrator.email,
            )
        )
        db.session.commit()
    login_as(client, "OnlyDeleteAdmin")

    response = client.post(
        "/account/delete",
        data={
            "password": DEFAULT_PASSWORD,
            "confirm_username": "OnlyDeleteAdmin",
        },
    )

    assert response.status_code == 409
    with app.app_context():
        assert db.session.get(User, administrator.id) is not None
        assert AdminUser.query.filter_by(user_id=administrator.id).count() == 1


def test_administrator_can_delete_account_when_another_admin_remains(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Allow an administrator to self-delete without removing all admin access.

    :param app: Isolated application containing two administrator accounts.
    :param client: Client authenticated as the administrator being deleted.
    :return: Nothing. The selected account/grant disappear and the other grant
        remains.
    """
    deleting_admin = create_user(app, "DeleteOneAdmin")
    remaining_admin = create_user(app, "DeleteRemainingAdmin")
    with app.app_context():
        db.session.add_all(
            [
                AdminUser(
                    user_id=deleting_admin.id,
                    email=deleting_admin.email,
                ),
                AdminUser(
                    user_id=remaining_admin.id,
                    email=remaining_admin.email,
                ),
            ]
        )
        db.session.commit()
    login_as(client, "DeleteOneAdmin")

    response = client.post(
        "/account/delete",
        data={
            "password": DEFAULT_PASSWORD,
            "confirm_username": "DeleteOneAdmin",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(User, deleting_admin.id) is None
        assert AdminUser.query.filter_by(user_id=deleting_admin.id).count() == 0
        assert AdminUser.query.filter_by(user_id=remaining_admin.id).count() == 1


def test_account_deletion_attempts_are_limited_to_three_per_hour(
) -> None:
    """Rate-limit repeated reauthentication guesses on the deletion endpoint.

    :return: Nothing. Three controlled 403 results are followed by HTTP 429,
        and the account remains stored.
    """
    rate_limited_app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_STORAGE_URI": "memory://",
            "RATELIMIT_KEY_PREFIX": f"delete-account-{uuid4().hex}",
        }
    )
    rate_client = rate_limited_app.test_client()
    user = create_user(rate_limited_app, "DeleteRateLimited")
    login_as(rate_client, "DeleteRateLimited")
    invalid_form = {
        "password": "WrongPassword1!",
        "confirm_username": "DeleteRateLimited",
    }

    first_statuses = [
        rate_client.post("/account/delete", data=invalid_form).status_code
        for _ in range(3)
    ]
    blocked = rate_client.post("/account/delete", data=invalid_form)

    assert first_statuses == [403, 403, 403]
    assert blocked.status_code == 429
    with rate_limited_app.app_context():
        assert db.session.get(User, user.id) is not None


def test_account_deletion_blocks_login_and_retains_anonymous_history(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Delete credentials while preserving anonymous support and forum history.

    :param app: Isolated application with two users and connected records.
    :param client: Client used first by the deleting user and then an admin.
    :return: Nothing. Login rejection, anonymization, retained content/images,
        retained anonymous reactions, administrative closure, and identity reuse are all
        asserted.
    """
    deleting_user = create_user(app, "DeleteComplete")
    administrator = create_user(app, "DeleteReviewAdmin")
    upload_path = Path(app.config["FORUM_UPLOAD_DIR"])
    image_filename = "a" * 32 + ".png"
    video_filename = "b" * 32 + ".mp4"
    (upload_path / image_filename).write_bytes(b"test image bytes")
    (upload_path / video_filename).write_bytes(b"test video bytes")

    with app.app_context():
        admin_record = AdminUser(
            user_id=administrator.id,
            email=administrator.email,
            added_by_user_id=deleting_user.id,
        )
        managed_symbol = ManagedSymbol(
            symbol="DELT",
            added_by_user_id=deleting_user.id,
        )
        retained_post = ForumPost(
            author_id=deleting_user.id,
            subject="Deleted account discussion remains",
            body="Keep this discussion to preserve the community history.",
            image_filename=image_filename,
        )
        retained_video_post = ForumPost(
            author_id=deleting_user.id,
            subject="Deleted account video discussion remains",
            body="Keep the separately validated video attachment too.",
            video_filename=video_filename,
        )
        surviving_post = ForumPost(
            author_id=administrator.id,
            subject="Surviving discussion",
            body="Only the deleted user's activity should disappear.",
        )
        support_report = BugReport(
            user_id=deleting_user.id,
            idempotency_key="f" * 64,
            description="Keep this report after deleting my account.",
        )
        db.session.add_all(
            [
                admin_record,
                managed_symbol,
                retained_post,
                retained_video_post,
                surviving_post,
                support_report,
                Watchlist(user_id=deleting_user.id, stock_symbol="AAPL"),
            ]
        )
        db.session.flush()
        other_comment = ForumComment(
            post_id=retained_post.id,
            author_id=administrator.id,
            body="This reply by an active account remains attributed.",
        )
        deleted_user_comment = ForumComment(
            post_id=surviving_post.id,
            author_id=deleting_user.id,
            body="Keep this comment but anonymize its deleted author.",
        )
        db.session.add_all([other_comment, deleted_user_comment])
        db.session.flush()
        db.session.add_all(
            [
                ForumPostLike(
                    user_id=administrator.id,
                    post_id=retained_post.id,
                ),
                ForumPostLike(
                    user_id=deleting_user.id,
                    post_id=surviving_post.id,
                ),
                ForumCommentLike(
                    user_id=deleting_user.id,
                    comment_id=other_comment.id,
                ),
                ForumPostDislike(
                    user_id=deleting_user.id,
                    post_id=retained_post.id,
                ),
                ForumCommentDislike(
                    user_id=deleting_user.id,
                    comment_id=deleted_user_comment.id,
                ),
            ]
        )
        db.session.commit()
        retained_post_id = retained_post.id
        retained_video_post_id = retained_video_post.id
        surviving_post_id = surviving_post.id
        other_comment_id = other_comment.id
        retained_anonymous_comment_id = deleted_user_comment.id
        report_id = support_report.id

    login_as(client, "DeleteComplete")
    response = client.post(
        "/account/delete",
        data={
            "password": DEFAULT_PASSWORD,
            "confirm_username": "DeleteComplete",
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    assert client.get("/account").status_code == 302
    failed_login = client.post(
        "/login",
        data={
            "email": "deletecomplete@example.com",
            "password": DEFAULT_PASSWORD,
        },
    )
    assert failed_login.status_code == 401
    assert client.get("/account").status_code == 302
    assert (upload_path / image_filename).exists()
    assert (upload_path / video_filename).exists()
    with app.app_context():
        assert db.session.get(User, deleting_user.id) is None
        retained_report = db.session.get(BugReport, report_id)
        assert retained_report is not None
        assert retained_report.user_id is None
        assert retained_report.description == (
            "Keep this report after deleting my account."
        )
        retained_post = db.session.get(ForumPost, retained_post_id)
        retained_video_post = db.session.get(
            ForumPost,
            retained_video_post_id,
        )
        retained_comment = db.session.get(
            ForumComment,
            retained_anonymous_comment_id,
        )
        active_author_comment = db.session.get(ForumComment, other_comment_id)
        assert retained_post is not None
        assert retained_post.author_id is None
        assert retained_post.image_filename == image_filename
        assert retained_video_post is not None
        assert retained_video_post.author_id is None
        assert retained_video_post.video_filename == video_filename
        assert db.session.get(ForumPost, surviving_post_id) is not None
        assert retained_comment is not None
        assert retained_comment.author_id is None
        assert active_author_comment is not None
        assert active_author_comment.author_id == administrator.id
        assert ForumComment.query.count() == 2
        assert ForumPostLike.query.count() == 2
        assert ForumCommentLike.query.count() == 1
        assert ForumPostDislike.query.count() == 1
        assert ForumCommentDislike.query.count() == 1
        assert ForumPostLike.query.filter_by(user_id=None).count() == 1
        assert ForumCommentLike.query.filter_by(user_id=None).count() == 1
        assert ForumPostDislike.query.one().user_id is None
        assert ForumCommentDislike.query.one().user_id is None
        assert Watchlist.query.filter_by(user_id=deleting_user.id).count() == 0
        assert db.session.get(ManagedSymbol, "DELT").added_by_user_id is None
        assert AdminUser.query.one().added_by_user_id is None

    forum_index_html = client.get("/forum/").get_data(as_text=True)
    retained_post_html = client.get(
        f"/forum/posts/{retained_post_id}"
    ).get_data(as_text=True)
    surviving_post_html = client.get(
        f"/forum/posts/{surviving_post_id}"
    ).get_data(as_text=True)
    assert "Deleted account discussion remains" in forum_index_html
    assert "Keep this discussion to preserve the community history." in retained_post_html
    assert "Keep this comment but anonymize its deleted author." in surviving_post_html
    assert "משתמש שנמחק" in forum_index_html
    assert "משתמש שנמחק" in retained_post_html
    assert "משתמש שנמחק" in surviving_post_html
    assert "DeleteComplete" not in forum_index_html
    assert "DeleteComplete" not in retained_post_html
    assert "DeleteComplete" not in surviving_post_html

    registration = client.post(
        "/register",
        data=registration_data("DeleteComplete"),
    )
    assert registration.status_code == 302
    with app.app_context():
        replacement_user = User.query.filter_by(
            email="deletecomplete@example.com"
        ).one()
        assert replacement_user.username == "DeleteComplete"
        assert db.session.get(BugReport, report_id).user_id is None
        assert ForumPostLike.query.filter_by(
            post_id=surviving_post_id
        ).one().user_id is None
        assert ForumCommentLike.query.filter_by(
            comment_id=other_comment_id
        ).one().user_id is None

    client.post("/logout")
    login_as(client, "DeleteReviewAdmin")
    admin_page = client.get("/admin/")
    admin_html = admin_page.get_data(as_text=True)
    assert admin_page.status_code == 200
    assert "משתמש שנמחק" in admin_html
    assert "DeleteComplete" not in admin_html
    assert "deletecomplete@example.com" not in admin_html

    closed = client.post(
        f"/admin/bug-reports/{report_id}/fixed",
        data={"resolution_note": "Closed after account removal."},
    )
    assert closed.status_code == 302
    with app.app_context():
        retained_report = db.session.get(BugReport, report_id)
        assert retained_report.fixed is True
        assert retained_report.closed_at is not None
        assert retained_report.resolution_note == "Closed after account removal."
        assert NotificationEvent.query.count() == 0
    (upload_path / image_filename).unlink(missing_ok=True)
    (upload_path / video_filename).unlink(missing_ok=True)


def test_account_deletion_database_failure_returns_503_and_rolls_back(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Map a commit failure to HTTP 503 without deleting the account.

    :param app: Isolated application containing the account.
    :param client: Authenticated client submitting a valid deletion request.
    :param monkeypatch: Pytest helper injecting the database commit failure.
    :return: Nothing. Retry guidance is defined and rollback preserves the row.
    """
    user = create_user(app, "DeleteDatabaseFail")
    login_as(client, "DeleteDatabaseFail")

    def fail_commit() -> None:
        """Raise a deterministic persistence failure at transaction commit.

        :return: Nothing. This helper always raises SQLAlchemyError.
        """
        raise SQLAlchemyError("forced account deletion failure")

    monkeypatch.setattr(db.session, "commit", fail_commit)
    response = client.post(
        "/account/delete",
        data={
            "password": DEFAULT_PASSWORD,
            "confirm_username": "DeleteDatabaseFail",
        },
    )

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    with app.app_context():
        assert db.session.get(User, user.id) is not None
    assert client.get("/account").status_code == 200
