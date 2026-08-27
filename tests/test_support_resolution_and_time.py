"""Focused support-resolution quotas and Israel-time regression coverage."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import db
from website.models import AdminUser, BugReport, NotificationEvent, User
from website.services import email_service, notification_service, report_service
from website.services import time_service

from .helpers import create_user, login_as


def grant_admin(app: Flask, user_id: int) -> None:
    """Grant administrator access to one persisted test account.

    :param app: Isolated Flask application owning the account.
    :param user_id: Database identifier of the account receiving the grant.
    :return: Nothing after the administrator record is committed.
    """
    with app.app_context():
        user = db.session.get(User, user_id)
        assert user is not None
        db.session.add(AdminUser(user_id=user.id, email=user.email))
        db.session.commit()


def create_open_report(
    app: Flask,
    user_id: int,
    key_digit: str,
    *,
    created_at: datetime | None = None,
) -> int:
    """Persist one open support request and return its internal identifier.

    :param app: Isolated Flask application owning the report database.
    :param user_id: Reporter account identifier.
    :param key_digit: Single hexadecimal digit repeated for idempotency.
    :param created_at: Optional deterministic naive-UTC opening timestamp.
    :return: Database identifier of the committed support request.
    """
    with app.app_context():
        report = BugReport(
            user_id=user_id,
            idempotency_key=key_digit * 64,
            description=f"Support request keyed by {key_digit}.",
            created_at=created_at,
        )
        db.session.add(report)
        db.session.commit()
        return report.id


def submit_report(client: FlaskClient, number: int) -> object:
    """Submit one valid, uniquely keyed support request through the route.

    :param client: Authenticated Flask client submitting the request.
    :param number: Integer encoded into a 64-character hexadecimal key.
    :return: Flask test response produced by the support route.
    """
    return client.post(
        "/reports/bug",
        data={
            "description": f"Support request number {number} needs investigation.",
            "idempotency_key": f"{number:064x}",
        },
    )


@pytest.mark.parametrize(
    ("stored_utc", "expected_text", "expected_iso"),
    [
        (
            datetime(2026, 1, 15, 12, 30),
            "15/01/2026 14:30",
            "2026-01-15T14:30:00+02:00",
        ),
        (
            datetime(2026, 8, 24, 12, 30),
            "24/08/2026 15:30",
            "2026-08-24T15:30:00+03:00",
        ),
    ],
)
def test_israel_time_conversion_handles_winter_and_summer_dst(
    stored_utc: datetime,
    expected_text: str,
    expected_iso: str,
) -> None:
    """Convert naive UTC with the correct seasonal Israel offset.

    :param stored_utc: Deterministic database-style naive UTC timestamp.
    :param expected_text: Expected human-facing Israel-local value.
    :param expected_iso: Expected offset-bearing Israel ISO value.
    :return: Nothing. Both visible and machine-readable formats are asserted.
    """
    assert time_service.format_israel_datetime(stored_utc) == expected_text
    assert time_service.israel_datetime_iso(stored_utc) == expected_iso


def test_israel_time_conversion_normalizes_aware_input_and_rejects_bad_types() -> None:
    """Normalize aware timestamps and fail explicitly for non-datetimes.

    :return: Nothing. Positive conversion and defined type failures are
        asserted without relying on the host computer's timezone.
    """
    aware_value = datetime(
        2026,
        8,
        24,
        15,
        30,
        tzinfo=timezone(timedelta(hours=3)),
    )

    assert time_service.israel_datetime_iso(aware_value) == (
        "2026-08-24T15:30:00+03:00"
    )
    assert time_service.format_israel_datetime(None) == ""
    assert time_service.israel_datetime_iso(None) == ""
    with pytest.raises(TypeError, match="timestamp must be a datetime"):
        time_service.as_israel_datetime("2026-08-24")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="timestamp format must be text"):
        time_service.format_israel_datetime(aware_value, 123)  # type: ignore[arg-type]


def test_support_history_renders_offset_aware_israel_times(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Render opening and closure values in Israel time, not raw UTC.

    :param app: Isolated Flask application with one resolved request.
    :param client: Client authenticated as the report owner.
    :return: Nothing. Visible values and ISO offsets are asserted.
    """
    reporter = create_user(app, "TimeReporter")
    with app.app_context():
        db.session.add(
            BugReport(
                user_id=reporter.id,
                idempotency_key="d" * 64,
                description="Verify Israel-local support timestamps.",
                fixed=True,
                created_at=datetime(2026, 8, 24, 8, 0),
                closed_at=datetime(2026, 8, 24, 9, 30),
                resolution_note="Resolved after checking the live service.",
            )
        )
        db.session.commit()
    login_as(client, "TimeReporter")

    response = client.get("/notifications")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "24/08/2026 11:00" in html
    assert 'datetime="2026-08-24T11:00:00+03:00"' in html
    assert "24/08/2026 12:30" in html
    assert 'datetime="2026-08-24T12:30:00+03:00"' in html
    assert "24/08/2026 08:00" not in html
    assert "24/08/2026 09:30" not in html


def test_bug_report_email_labels_and_formats_israel_submission_time(
    app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Put a DST-aware Israel timestamp in the team's plain-text email.

    :param app: Isolated Flask app carrying the team recipient configuration.
    :param monkeypatch: Pytest helper fixing time and capturing email delivery.
    :return: Nothing. The body must show summer Israel time, not raw UTC.
    """
    captured: dict[str, str] = {}
    user = SimpleNamespace(username="Dana", email="dana@example.com")

    def capture_email(recipient: str, subject: str, body: str) -> None:
        """Capture one generated support email without network delivery.

        :param recipient: Configured support inbox.
        :param subject: Generated support-email subject.
        :param body: Generated plain-text support-email body.
        :return: Nothing after copying the values for assertions.
        """
        captured.update(recipient=recipient, subject=subject, body=body)

    app.config["BUG_REPORT_EMAIL_TO"] = "support@example.com"
    monkeypatch.setattr(email_service, "send_email", capture_email)
    monkeypatch.setattr(
        report_service,
        "utc_now",
        lambda: datetime(2026, 8, 24, 12, 0),
    )

    with app.app_context():
        report_service.send_bug_report(
            user,  # type: ignore[arg-type]
            "The chart is missing its latest candle.",
            "/stocks/AAPL",
            "pytest-agent",
        )

    assert captured["recipient"] == "support@example.com"
    assert "Submitted (Israel time): 2026-08-24 15:00:00 IDT" in captured["body"]
    assert "2026-08-24 12:00:00" not in captured["body"]


def test_admin_closes_report_with_plain_text_note_and_owner_sees_it_escaped(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Persist, notify, and safely render an administrator's optional note.

    :param app: Isolated Flask application with reporter and administrator.
    :param client: Client used by the administrator and then the reporter.
    :param monkeypatch: Pytest helper fixing the closure timestamp.
    :return: Nothing. Database, outbox, Israel time, and escaping are checked.
    """
    reporter = create_user(app, "NoteReporter")
    administrator = create_user(app, "NoteAdmin")
    grant_admin(app, administrator.id)
    report_id = create_open_report(
        app,
        reporter.id,
        "e",
        created_at=datetime(2026, 8, 24, 8, 0),
    )
    note = "  Fixed <script>alert('note')</script>\nAfter cache refresh.  "
    monkeypatch.setattr(
        report_service,
        "utc_now",
        lambda: datetime(2026, 8, 24, 9, 30),
    )
    login_as(client, "NoteAdmin")

    response = client.post(
        f"/admin/bug-reports/{report_id}/fixed",
        data={"resolution_note": note},
    )

    assert response.status_code == 302
    with app.app_context():
        saved = db.session.get(BugReport, report_id)
        assert saved is not None
        assert saved.fixed is True
        assert saved.closed_at == datetime(2026, 8, 24, 9, 30)
        assert saved.resolution_note == (
            "Fixed <script>alert('note')</script>\nAfter cache refresh."
        )
        event = NotificationEvent.query.filter_by(
            event_type=notification_service.BUG_REPORT_FIXED_EVENT,
            source_id=str(report_id),
        ).one()
        assert saved.resolution_note in event.body
        assert event.payload["resolution_note"] == saved.resolution_note

    client.post("/logout")
    login_as(client, "NoteReporter")
    owner_html = client.get("/notifications").get_data(as_text=True)
    assert "24/08/2026 12:30" in owner_html
    assert "Fixed &lt;script&gt;alert(&#39;note&#39;)&lt;/script&gt;" in owner_html
    assert "<script>alert('note')</script>" not in owner_html


def test_admin_can_close_report_without_resolution_note(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Treat an omitted or whitespace-only administrator note as optional.

    :param app: Isolated Flask application with reporter and administrator.
    :param client: Authenticated administrator client.
    :return: Nothing. The closure succeeds with a NULL note and clean payload.
    """
    reporter = create_user(app, "BlankNoteReporter")
    administrator = create_user(app, "BlankNoteAdmin")
    grant_admin(app, administrator.id)
    report_id = create_open_report(app, reporter.id, "b")
    login_as(client, "BlankNoteAdmin")

    response = client.post(
        f"/admin/bug-reports/{report_id}/fixed",
        data={"resolution_note": "  \r\n  "},
    )

    assert response.status_code == 302
    with app.app_context():
        saved = db.session.get(BugReport, report_id)
        assert saved is not None
        assert saved.fixed is True
        assert saved.resolution_note is None
        event = NotificationEvent.query.filter_by(source_id=str(report_id)).one()
        assert "resolution_note" not in event.payload
        assert "הערת הצוות" not in event.body


@pytest.mark.parametrize(
    ("form_data", "expected_status"),
    [
        ({"resolution_note": "x" * 1001}, 413),
        ({"resolution_note": (BytesIO(b"not plain text"), "note.txt")}, 400),
    ],
)
def test_invalid_resolution_note_returns_defined_error_without_closing(
    app: Flask,
    client: FlaskClient,
    form_data: dict[str, object],
    expected_status: int,
) -> None:
    """Reject oversized or uploaded-file notes without changing report state.

    :param app: Isolated Flask application with one open support request.
    :param client: Authenticated administrator client.
    :param form_data: Invalid note payload under test.
    :param expected_status: Defined HTTP 400 or 413 response.
    :return: Nothing. State and notification outbox remain unchanged.
    """
    reporter = create_user(app, f"InvalidNoteReporter{expected_status}")
    administrator = create_user(app, f"InvalidNoteAdmin{expected_status}")
    grant_admin(app, administrator.id)
    report_id = create_open_report(app, reporter.id, "c")
    login_as(client, f"InvalidNoteAdmin{expected_status}")

    response = client.post(
        f"/admin/bug-reports/{report_id}/fixed",
        data=form_data,
    )

    assert response.status_code == expected_status
    with app.app_context():
        saved = db.session.get(BugReport, report_id)
        assert saved is not None
        assert saved.fixed is None
        assert saved.closed_at is None
        assert saved.resolution_note is None
        assert NotificationEvent.query.count() == 0


def test_resolution_note_service_type_validation_has_http_400_mapping() -> None:
    """Define HTTP 400 for non-string resolution values at the service edge.

    :return: Nothing. The controlled domain exception and status are asserted.
    """
    with pytest.raises(report_service.ReportValidationError) as captured:
        report_service.normalize_resolution_note(["not", "text"])

    assert captured.value.status_code == 400
    assert "plain text" in str(captured.value)


def test_resolution_note_accepts_the_exact_documented_length_boundary() -> None:
    """Accept exactly 1,000 note characters without truncating user-visible text.

    :return: Nothing. The full boundary value is returned unchanged.
    """
    boundary_note = "x" * report_service.MAX_RESOLUTION_NOTE_LENGTH

    assert report_service.normalize_resolution_note(boundary_note) == boundary_note


def test_five_open_support_requests_are_allowed_but_sixth_isolated_by_user(
    app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Enforce the five-open-request boundary independently per account.

    :param app: Isolated Flask application with two authenticated reporters.
    :param monkeypatch: Pytest helper replacing synchronous email delivery.
    :return: Nothing. Boundary, duplicate replay, isolation, and counts are
        asserted with the defined HTTP 409 quota response.
    """
    alice = create_user(app, "QuotaAlice")
    bob = create_user(app, "QuotaBob")
    alice_client = app.test_client()
    bob_client = app.test_client()
    login_as(alice_client, "QuotaAlice")
    login_as(bob_client, "QuotaBob")
    deliveries: list[int] = []

    def capture_delivery(
        user: User,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        """Record one accepted support email without using SMTP.

        :param user: Authenticated report owner.
        :param description: Validated support text.
        :param page_url: Optional originating page URL.
        :param user_agent: Bounded browser metadata.
        :return: Nothing after recording the owner identifier.
        """
        del description, page_url, user_agent
        deliveries.append(user.id)

    monkeypatch.setattr(report_service, "send_bug_report", capture_delivery)

    accepted = [submit_report(alice_client, number) for number in range(5)]
    duplicate = submit_report(alice_client, 0)
    rejected = submit_report(alice_client, 5)
    bob_response = submit_report(bob_client, 100)

    assert [response.status_code for response in accepted] == [302] * 5
    assert duplicate.status_code == 302
    assert rejected.status_code == 409
    assert bob_response.status_code == 302
    assert deliveries.count(alice.id) == 5
    assert deliveries.count(bob.id) == 1
    with app.app_context():
        assert BugReport.query.filter_by(user_id=alice.id).count() == 5
        assert BugReport.query.filter_by(user_id=bob.id).count() == 1


def test_concurrent_support_requests_cannot_both_claim_the_fifth_open_slot(
    app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Serialize the final open-support slot on production PostgreSQL.

    :param app: Support application backed by the configured test engine.
    :param monkeypatch: Pytest helper replacing synchronous SMTP delivery.
    :return: Nothing. Two simultaneous submissions at four existing open
        requests yield exactly one redirect and one defined HTTP 409 response,
        with one new row, one delivery, and no duplicate or partial state.
    """
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("SELECT FOR UPDATE support quota race requires PostgreSQL")
    reporter = create_user(app, "ConcurrentSupportQuota")
    for key_digit in ("0", "1", "2", "3"):
        create_open_report(app, reporter.id, key_digit)
    with app.app_context():
        db.session.remove()

    deliveries: list[str] = []
    delivery_lock = threading.Lock()

    def capture_delivery(
        user: User,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        """Record the one accepted concurrent support-email attempt.

        :param user: Authenticated owner of the accepted support request.
        :param description: Validated support-request text.
        :param page_url: Optional originating page URL.
        :param user_agent: Bounded browser metadata.
        :return: Nothing after recording the accepted request description.
        """
        del page_url, user_agent
        assert user.id == reporter.id
        with delivery_lock:
            deliveries.append(description)

    monkeypatch.setattr(report_service, "send_bug_report", capture_delivery)
    clients = [app.test_client(), app.test_client()]
    for concurrent_client in clients:
        login_as(concurrent_client, "ConcurrentSupportQuota")
    barrier = threading.Barrier(2)
    statuses: list[int] = []
    failures: list[BaseException] = []

    def submit_at_boundary(concurrent_client: FlaskClient, number: int) -> None:
        """Submit one independently keyed request at the shared fifth slot.

        :param concurrent_client: Independently authenticated Flask client.
        :param number: Unique integer encoded into the request and key.
        :return: Nothing. The response status is retained for assertions.
        """
        try:
            barrier.wait(timeout=10)
            response = submit_report(concurrent_client, number)
            statuses.append(response.status_code)
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    threads = [
        threading.Thread(
            target=submit_at_boundary,
            args=(concurrent_client, number),
        )
        for number, concurrent_client in zip((1000, 1001), clients, strict=True)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert all(not thread.is_alive() for thread in threads)
    assert failures == []
    assert sorted(statuses) == [302, 409]
    assert len(deliveries) == 1
    with app.app_context():
        reports = BugReport.query.filter_by(user_id=reporter.id).all()
        concurrent_reports = [
            report for report in reports if report.description in deliveries
        ]
        assert len(reports) == 5
        assert len({report.idempotency_key for report in reports}) == 5
        assert len(concurrent_reports) == 1
        assert concurrent_reports[0].delivery_status == "delivered"
        assert concurrent_reports[0].delivered_at is not None


def test_admin_closure_frees_one_open_support_request_slot(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Allow a new request after an administrator closes one of five open.

    :param app: Isolated Flask application with reporter and administrator.
    :param client: Client switched between reporter and administrator sessions.
    :param monkeypatch: Pytest helper replacing synchronous report email.
    :return: Nothing. Retained history contains six rows but only five open.
    """
    reporter = create_user(app, "ReusableQuotaReporter")
    administrator = create_user(app, "ReusableQuotaAdmin")
    grant_admin(app, administrator.id)
    monkeypatch.setattr(
        report_service,
        "send_bug_report",
        lambda user, description, page_url, user_agent: None,
    )
    login_as(client, "ReusableQuotaReporter")
    assert [submit_report(client, number).status_code for number in range(5)] == [
        302,
        302,
        302,
        302,
        302,
    ]
    with app.app_context():
        report_id = (
            BugReport.query.filter_by(user_id=reporter.id)
            .order_by(BugReport.id.asc())
            .first()
            .id
        )

    client.post("/logout")
    login_as(client, "ReusableQuotaAdmin")
    assert client.post(f"/admin/bug-reports/{report_id}/fixed").status_code == 302
    client.post("/logout")
    login_as(client, "ReusableQuotaReporter")

    assert submit_report(client, 5).status_code == 302
    with app.app_context():
        reports = BugReport.query.filter_by(user_id=reporter.id).all()
        assert len(reports) == 6
        assert sum(report.fixed is None for report in reports) == 5


def test_timestamp_templates_stock_javascript_and_support_limit_copy() -> None:
    """Keep time surfaces on Israel time and disclose the open-request cap.

    :return: Nothing. Template filters, browser Intl configuration, and the
        support-form limit text are checked as source-level regression guards.
    """
    template_root = (
        Path(__file__).resolve().parents[1]
        / "stockvision_landing"
        / "web"
        / "website"
        / "templates"
    )
    filtered_templates = [
        template_root / "admin.html",
        template_root / "notifications_overview.html",
        template_root / "forum" / "index.html",
        template_root / "forum" / "post_detail.html",
        template_root / "forum" / "_comment.html",
    ]
    for template_path in filtered_templates:
        html = template_path.read_text(encoding="utf-8")
        assert "|israel_datetime" in html
        assert ".created_at.strftime(" not in html
        assert ".closed_at.strftime(" not in html

    stocks_html = (template_root / "stocks.html").read_text(encoding="utf-8")
    detail_html = (template_root / "stock_detail.html").read_text(encoding="utf-8")
    bug_report_html = (template_root / "bug_report.html").read_text(
        encoding="utf-8"
    )
    assert 'timeZone: "Asia/Jerusalem"' in stocks_html
    assert 'timeZone: "Asia/Jerusalem"' in detail_html
    assert "formatIsraelTime" in stocks_html
    assert "formatIsraelDateTime" in detail_html
    assert "5 פניות פתוחות" in bug_report_html
