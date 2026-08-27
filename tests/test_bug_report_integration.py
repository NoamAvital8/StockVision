from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch
from sqlalchemy.exc import IntegrityError

from website import db
from website.models import (
    AdminUser,
    BugReport,
    NotificationDelivery,
    NotificationEvent,
    User,
    utc_now,
)
from website.services import notification_service
from website.services import report_service

from .helpers import create_user, login_as


VALID_IDEMPOTENCY_KEY = "a" * 64


def test_bug_report_uses_a_dedicated_authenticated_page(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The nav link opens a full report form instead of a clipped side panel."""
    create_user(app, "ReportPageUser")
    login_as(client, "ReportPageUser")

    home = client.get("/")
    page = client.get("/reports/bug")
    home_html = home.get_data(as_text=True)
    page_html = page.get_data(as_text=True)

    assert home.status_code == 200
    assert page.status_code == 200
    assert 'href="/reports/bug"' in home_html
    assert "nav-menu-report" not in home_html
    assert "bug-report-page" in page_html
    assert 'action="/reports/bug"' in page_html
    assert 'id="bug-report-description"' in page_html
    assert 'maxlength="4000"' in page_html
    assert 'minlength="10"' in page_html


def test_anonymous_bug_report_page_redirects_to_login(client: FlaskClient) -> None:
    """Only signed-in users may view the report form."""
    response = client.get("/reports/bug")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def grant_admin(app: Flask, user_id: int) -> None:
    """Grant one existing test user administrator access.

    :param app: Isolated Flask application owning the account.
    :param user_id: Database identifier of the user receiving the grant.
    :return: Nothing after the administrator record commits.
    """
    with app.app_context():
        user = db.session.get(User, user_id)
        assert user is not None
        db.session.add(AdminUser(user_id=user.id, email=user.email))
        db.session.commit()


def test_authenticated_user_can_submit_bug_report(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A valid authenticated report is delivered and redirects with HTTP 302."""
    create_user(app, "Alice")
    login_as(client, "Alice")
    captured: dict[str, str] = {}

    def capture_report(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        captured["description"] = description
        captured["page_url"] = page_url
        captured["user_agent"] = user_agent

    monkeypatch.setattr(report_service, "send_bug_report", capture_report)

    response = client.post(
        "/reports/bug",
        data={
            "description": "The chart button stopped responding.",
            "page_url": "http://localhost/stocks/AAPL",
            "next": "/stocks",
            "idempotency_key": VALID_IDEMPOTENCY_KEY,
        },
        headers={"User-Agent": "StockVision-Test"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/stocks")
    assert captured == {
        "description": "The chart button stopped responding.",
        "page_url": "http://localhost/stocks/AAPL",
        "user_agent": "StockVision-Test",
    }
    with app.app_context():
        saved_report = BugReport.query.one()
        assert saved_report.idempotency_key == VALID_IDEMPOTENCY_KEY
        assert saved_report.delivery_status == "delivered"
        assert saved_report.delivered_at is not None
        assert saved_report.fixed is None
        assert saved_report.closed_at is None


def test_anonymous_bug_report_redirects_without_delivery(
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """An anonymous report receives a login redirect and is never delivered."""
    called = False

    def unexpected_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(report_service, "send_bug_report", unexpected_delivery)

    response = client.post(
        "/reports/bug",
        data={
            "description": "A sufficiently long anonymous report.",
            "idempotency_key": VALID_IDEMPOTENCY_KEY,
        },
    )

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert called is False


def test_short_bug_report_returns_bad_request(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A report shorter than ten characters returns HTTP 400."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post(
        "/reports/bug",
        data={"description": "short", "idempotency_key": VALID_IDEMPOTENCY_KEY},
    )

    assert response.status_code == 400


def test_oversized_bug_report_returns_payload_too_large(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A report over 4000 characters returns HTTP 413."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post(
        "/reports/bug",
        data={"description": "x" * 4001, "idempotency_key": VALID_IDEMPOTENCY_KEY},
    )

    assert response.status_code == 413


def test_missing_email_configuration_returns_service_unavailable(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Missing SMTP configuration is represented by HTTP 503."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    def configuration_failure(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        raise report_service.ReportConfigurationError("missing SMTP settings")

    monkeypatch.setattr(report_service, "send_bug_report", configuration_failure)

    response = client.post(
        "/reports/bug",
        data={
            "description": "The report service is not configured.",
            "idempotency_key": VALID_IDEMPOTENCY_KEY,
        },
    )

    assert response.status_code == 503


def test_email_delivery_failure_returns_bad_gateway(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """An SMTP delivery failure is represented by HTTP 502."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    def delivery_failure(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        raise report_service.ReportDeliveryError("SMTP unavailable")

    monkeypatch.setattr(report_service, "send_bug_report", delivery_failure)

    response = client.post(
        "/reports/bug",
        data={
            "description": "The report email could not be delivered.",
            "idempotency_key": VALID_IDEMPOTENCY_KEY,
        },
    )

    assert response.status_code == 502


def test_bug_report_rejects_external_redirect_target(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A protocol-relative redirect target is replaced with the local home URL."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    def successful_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        return None

    monkeypatch.setattr(report_service, "send_bug_report", successful_delivery)

    response = client.post(
        "/reports/bug",
        data={
            "description": "This report tests redirect validation.",
            "next": "//evil.example/phishing",
            "idempotency_key": VALID_IDEMPOTENCY_KEY,
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    assert "evil.example" not in response.headers["Location"]


def test_duplicate_idempotency_key_saves_and_delivers_only_once(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Repeated submissions with one key create and deliver exactly one report."""
    create_user(app, "Alice")
    login_as(client, "Alice")
    delivery_count = 0

    def count_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        nonlocal delivery_count
        delivery_count += 1

    monkeypatch.setattr(report_service, "send_bug_report", count_delivery)
    data = {
        "description": "The same report was submitted more than once.",
        "idempotency_key": VALID_IDEMPOTENCY_KEY,
    }

    first_response = client.post("/reports/bug", data=data)
    duplicate_response = client.post("/reports/bug", data=data)

    assert first_response.status_code == 302
    assert duplicate_response.status_code == 302
    assert delivery_count == 1
    with app.app_context():
        assert BugReport.query.count() == 1


def test_missing_idempotency_key_returns_bad_request(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A report without an idempotency key returns HTTP 400 and is not saved."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post(
        "/reports/bug",
        data={"description": "This report has no idempotency key."},
    )

    assert response.status_code == 400
    with app.app_context():
        assert BugReport.query.count() == 0


def test_invalid_idempotency_key_returns_bad_request(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A malformed idempotency key returns HTTP 400 and is not saved."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post(
        "/reports/bug",
        data={
            "description": "This report has a malformed idempotency key.",
            "idempotency_key": "'; DROP TABLE bug_report; --",
        },
    )

    assert response.status_code == 400
    with app.app_context():
        assert BugReport.query.count() == 0
        assert User.query.count() == 1


def test_sql_shaped_description_is_stored_as_plain_data(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """SQL-looking report text is stored literally and cannot execute as SQL."""
    create_user(app, "Alice")
    login_as(client, "Alice")
    sql_shaped_text = "Chart failed'); DROP TABLE user; --"
    monkeypatch.setattr(
        report_service,
        "send_bug_report",
        lambda user, description, page_url, user_agent: None,
    )

    response = client.post(
        "/reports/bug",
        data={
            "description": sql_shaped_text,
            "idempotency_key": "b" * 64,
        },
    )

    assert response.status_code == 302
    with app.app_context():
        assert BugReport.query.one().description == sql_shaped_text
        assert User.query.count() == 1


def test_user_overview_lists_only_owned_reports_and_escapes_code_shaped_text(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Show persistent report history without executing or leaking its text.

    :param app: Isolated Flask application with two report owners.
    :param client: Client authenticated as only one of those owners.
    :return: Nothing. Assertions verify ownership, status, and HTML escaping.
    """
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
    alice_text = "Chart failed <script>alert('report')</script>"
    with app.app_context():
        db.session.add_all(
            [
                BugReport(
                    user_id=alice.id,
                    idempotency_key="1" * 64,
                    description=alice_text,
                ),
                BugReport(
                    user_id=bob.id,
                    idempotency_key="2" * 64,
                    description="Bob's private support request.",
                ),
            ]
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.get("/notifications")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "ההתראות והפניות שלי" in html
    assert "Chart failed" in html
    assert "&lt;script&gt;" in html
    assert "<script>alert('report')</script>" not in html
    assert "Bob's private support request." not in html
    assert "פתוחה" in html


def test_admin_can_close_report_and_queue_owner_notification(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Close an open report atomically and retain it in the user's history.

    :param app: Isolated Flask application with reporter and administrator.
    :param client: Client used by both accounts in sequence.
    :return: Nothing. Assertions verify admin UI, state, timestamp, and outbox.
    """
    reporter = create_user(app, "Reporter")
    administrator = create_user(app, "SupportAdmin")
    grant_admin(app, administrator.id)
    with app.app_context():
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="3" * 64,
            description="The portfolio chart stays empty after refresh.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id

    login_as(client, "SupportAdmin")
    admin_page = client.get("/admin/")
    assert admin_page.status_code == 200
    assert "The portfolio chart stays empty after refresh." in admin_page.get_data(
        as_text=True
    )

    closure = client.post(f"/admin/bug-reports/{report_id}/fixed")

    assert closure.status_code == 302
    with app.app_context():
        saved_report = db.session.get(BugReport, report_id)
        assert saved_report is not None
        assert saved_report.fixed is True
        assert saved_report.closed_at is not None
        event = NotificationEvent.query.filter_by(
            event_type=notification_service.BUG_REPORT_FIXED_EVENT,
            source_type="bug_report",
            source_id=str(report_id),
        ).one()
        assert event.user_id == reporter.id
        assert event.target_url == "/notifications"
        delivery = NotificationDelivery.query.filter_by(event_id=event.id).one()
        assert delivery.channel == notification_service.EMAIL_CHANNEL

    closed_admin_page = client.get("/admin/").get_data(as_text=True)
    assert "The portfolio chart stays empty after refresh." not in closed_admin_page
    client.post("/logout")
    login_as(client, "Reporter")
    user_page = client.get("/notifications").get_data(as_text=True)
    assert "The portfolio chart stays empty after refresh." in user_page
    assert "טופלה" in user_page


def test_non_admin_cannot_close_report(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Reject a regular user's report-closure attempt with HTTP 403.

    :param app: Isolated Flask application with one report owner.
    :param client: Client authenticated without an administrator grant.
    :return: Nothing. Assertions verify authorization and unchanged state.
    """
    reporter = create_user(app, "Reporter")
    with app.app_context():
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="4" * 64,
            description="A regular user must not close this report.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id
    login_as(client, "Reporter")

    response = client.post(f"/admin/bug-reports/{report_id}/fixed")

    assert response.status_code == 403
    with app.app_context():
        unchanged = db.session.get(BugReport, report_id)
        assert unchanged is not None
        assert unchanged.fixed is None
        assert unchanged.closed_at is None


def test_owner_deletes_report_from_user_and_admin_tables(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Delete one owned request and remove it from both support views.

    :param app: Isolated application containing a reporter and administrator.
    :param client: Client switched between the two authenticated accounts.
    :return: Nothing. The database row and both rendered table entries vanish.
    """
    reporter = create_user(app, "DeleteReportOwner")
    administrator = create_user(app, "DeleteReportAdmin")
    grant_admin(app, administrator.id)
    description = "Remove this support request from both support tables."
    with app.app_context():
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="d" * 64,
            description=description,
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id

    login_as(client, "DeleteReportOwner")
    owner_page = client.get("/notifications").get_data(as_text=True)
    assert description in owner_page
    assert f'/notifications/bug-reports/{report_id}/delete' in owner_page

    response = client.post(
        f"/notifications/bug-reports/{report_id}/delete",
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "הפנייה נמחקה." in response.get_data(as_text=True)
    assert description not in response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(BugReport, report_id) is None

    client.post("/logout")
    login_as(client, "DeleteReportAdmin")
    assert description not in client.get("/admin/").get_data(as_text=True)


def test_user_cannot_delete_another_users_or_missing_report(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Return the same HTTP 404 without revealing report ownership.

    :param app: Isolated application containing two ordinary accounts.
    :param client: Client authenticated as the account that does not own the row.
    :return: Nothing. Both negative requests return 404 and retain the report.
    """
    owner = create_user(app, "ProtectedReportOwner")
    create_user(app, "ReportDeletionAttacker")
    with app.app_context():
        report = BugReport(
            user_id=owner.id,
            idempotency_key="e" * 64,
            description="Only this report owner may delete the row.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id
    login_as(client, "ReportDeletionAttacker")

    foreign_response = client.post(
        f"/notifications/bug-reports/{report_id}/delete"
    )
    missing_response = client.post(
        "/notifications/bug-reports/999999/delete"
    )

    assert foreign_response.status_code == 404
    assert missing_response.status_code == 404
    assert "העמוד לא נמצא" in foreign_response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(BugReport, report_id) is not None


def test_report_deletion_database_failure_returns_503_and_rolls_back(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Keep an owned support request when its deletion cannot commit.

    :param app: Isolated application containing one report owner and row.
    :param client: Client authenticated as the report owner.
    :param monkeypatch: Pytest helper injecting a deterministic commit failure.
    :return: Nothing. The route returns HTTP 503 and rollback retains the row.
    """
    owner = create_user(app, "ReportDeleteRollback")
    with app.app_context():
        report = BugReport(
            user_id=owner.id,
            idempotency_key="f" * 64,
            description="Retain this request when deletion storage fails.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id
    login_as(client, "ReportDeleteRollback")

    def fail_commit() -> None:
        """Raise the persistence exception exercised by the route.

        :return: Nothing. This helper always raises ``IntegrityError``.
        """
        raise IntegrityError("forced report deletion failure", {}, None)

    monkeypatch.setattr(db.session, "commit", fail_commit)
    response = client.post(f"/notifications/bug-reports/{report_id}/delete")

    assert response.status_code == 503
    assert "השירות אינו זמין" in response.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(BugReport, report_id) is not None


def test_fixed_report_notification_prefers_active_web_push(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Match stock/forum channel selection for a push-subscribed reporter.

    :param app: Isolated Flask application with an active push subscription.
    :param client: Authenticated administrator client closing the report.
    :return: Nothing. The queued delivery must target Web Push, not email.
    """
    reporter = create_user(app, "PushReporter")
    administrator = create_user(app, "PushSupportAdmin")
    grant_admin(app, administrator.id)
    with app.app_context():
        notification_service.register_push_subscription(
            reporter.id,
            "https://push.example.test/bug-report-owner",
            "p" * 64,
            "a" * 24,
        )
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="8" * 64,
            description="Notify this reporter through the installed web app.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id
    login_as(client, "PushSupportAdmin")

    response = client.post(f"/admin/bug-reports/{report_id}/fixed")

    assert response.status_code == 302
    with app.app_context():
        event = NotificationEvent.query.filter_by(
            event_type=notification_service.BUG_REPORT_FIXED_EVENT,
            source_id=str(report_id),
        ).one()
        deliveries = NotificationDelivery.query.filter_by(event_id=event.id).all()
        assert [delivery.channel for delivery in deliveries] == [
            notification_service.WEB_PUSH_CHANNEL
        ]


def test_closing_missing_and_already_fixed_reports_returns_defined_errors(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Return HTTP 404 for missing and 409 for repeated closure requests.

    :param app: Isolated Flask application with an administrator.
    :param client: Authenticated administrator client.
    :return: Nothing. Assertions verify both defined status codes.
    """
    reporter = create_user(app, "Reporter")
    administrator = create_user(app, "SupportAdmin")
    grant_admin(app, administrator.id)
    with app.app_context():
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="5" * 64,
            description="This report will be closed exactly once.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id
    login_as(client, "SupportAdmin")

    assert client.post("/admin/bug-reports/999999/fixed").status_code == 404
    assert client.post(f"/admin/bug-reports/{report_id}/fixed").status_code == 302
    assert client.post(f"/admin/bug-reports/{report_id}/fixed").status_code == 409


def test_notification_failure_rolls_back_report_closure(
    app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Keep the report open when its durable notification cannot be created.

    :param app: Isolated Flask application with one open report.
    :param monkeypatch: Pytest helper injecting a notification-domain failure.
    :return: Nothing. Resolution fields remain null after rollback.
    """
    reporter = create_user(app, "RollbackReporter")
    with app.app_context():
        report = BugReport(
            user_id=reporter.id,
            idempotency_key="9" * 64,
            description="Keep this open if notification storage fails.",
        )
        db.session.add(report)
        db.session.commit()
        report_id = report.id

        def reject_notification(**kwargs: object) -> NotificationEvent:
            """Simulate an internal outbox validation failure.

            :param kwargs: Notification fields supplied by report resolution.
            :return: Nothing; this helper always raises the domain error.
            """
            del kwargs
            raise notification_service.NotificationValidationError(
                "injected outbox failure"
            )

        monkeypatch.setattr(
            notification_service,
            "queue_notification_event",
            reject_notification,
        )
        with pytest.raises(report_service.ReportPersistenceError):
            report_service.mark_bug_report_fixed(
                report_id,
                "This note must roll back with the failed notification.",
            )

        unchanged = db.session.get(BugReport, report_id)
        assert unchanged is not None
        assert unchanged.fixed is None
        assert unchanged.closed_at is None
        assert unchanged.resolution_note is None


def test_user_timestamp_pair_is_a_unique_natural_report_key(app: Flask) -> None:
    """Enforce the requested composite key without discarding the internal ID.

    :param app: Isolated Flask application with a fresh current schema.
    :return: Nothing. A duplicate user/timestamp pair must fail integrity.
    """
    reporter = create_user(app, "Reporter")
    opened_at = utc_now()
    with app.app_context():
        db.session.add_all(
            [
                BugReport(
                    user_id=reporter.id,
                    idempotency_key="6" * 64,
                    description="First report at this exact timestamp.",
                    created_at=opened_at,
                ),
                BugReport(
                    user_id=reporter.id,
                    idempotency_key="7" * 64,
                    description="Second report at this exact timestamp.",
                    created_at=opened_at,
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
