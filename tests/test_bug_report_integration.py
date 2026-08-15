from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website.models import BugReport, User
from website.services import report_service

from .helpers import create_user, login_as


VALID_IDEMPOTENCY_KEY = "a" * 64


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
