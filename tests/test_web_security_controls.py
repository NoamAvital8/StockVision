from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import create_app
from website.models import BugReport, User
from website.services import report_service

from .helpers import DEFAULT_PASSWORD, create_user, email_for, login_as, registration_data


def security_test_app(**overrides: object) -> Flask:
    """Create an isolated app with explicit security-control configuration."""
    config: dict[str, object] = {
        "TESTING": True,
        "SECRET_KEY": "security-control-test-secret",
        "LIVE_PREDICTIONS_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "RATELIMIT_STORAGE_URI": "memory://",
        "RATELIMIT_KEY_PREFIX": f"test-{uuid.uuid4().hex}",
    }
    config.update(overrides)
    return create_app(config)


@pytest.fixture
def csrf_app() -> Iterator[Flask]:
    """Create an app with CSRF enabled and rate limiting disabled."""
    yield security_test_app(
        WTF_CSRF_ENABLED=True,
        RATELIMIT_ENABLED=False,
    )


@pytest.fixture
def rate_limited_app() -> Iterator[Flask]:
    """Create an app with rate limiting enabled and CSRF disabled."""
    yield security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
    )


def csrf_token_from(html: str) -> str:
    """Extract the signed CSRF token rendered in one HTML form."""
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_every_post_form_renders_a_csrf_token() -> None:
    """Every state-changing HTML form includes the signed CSRF field."""
    template_root = (
        Path(__file__).resolve().parents[1]
        / "stockvision_landing"
        / "web"
        / "website"
        / "templates"
    )
    post_form_count = 0

    for template_path in template_root.rglob("*.html"):
        html = template_path.read_text(encoding="utf-8")
        forms = re.findall(r"<form\b.*?</form>", html, flags=re.IGNORECASE | re.DOTALL)
        for form in forms:
            if not re.search(r'method="post"', form, flags=re.IGNORECASE):
                continue
            post_form_count += 1
            assert 'name="csrf_token"' in form, template_path.name

    assert post_form_count >= 18


def test_post_without_csrf_token_returns_bad_request(csrf_app: Flask) -> None:
    """A state-changing request without a CSRF token returns HTTP 400."""
    client = csrf_app.test_client()

    response = client.post("/register", data=registration_data("Alice"))

    assert response.status_code == 400
    with csrf_app.app_context():
        assert User.query.count() == 0


def test_valid_csrf_token_allows_registration(csrf_app: Flask) -> None:
    """A token from the same browser session permits the protected POST."""
    client = csrf_app.test_client()
    token = csrf_token_from(client.get("/register").get_data(as_text=True))
    form = registration_data("Alice")
    form["csrf_token"] = token

    response = client.post("/register", data=form)

    assert response.status_code == 302
    with csrf_app.app_context():
        assert User.query.filter_by(email=email_for("Alice")).one()


def test_csrf_token_from_another_session_is_rejected(csrf_app: Flask) -> None:
    """A signed token copied from a different browser session returns HTTP 400."""
    first_client = csrf_app.test_client()
    second_client = csrf_app.test_client()
    stolen_token = csrf_token_from(
        first_client.get("/register").get_data(as_text=True)
    )
    form = registration_data("Alice")
    form["csrf_token"] = stolen_token

    response = second_client.post("/register", data=form)

    assert response.status_code == 400


def test_logout_requires_post_and_valid_csrf_token(csrf_app: Flask) -> None:
    """Logout rejects GET and tokenless POST but accepts a session-bound token."""
    client = csrf_app.test_client()
    register_token = csrf_token_from(
        client.get("/register").get_data(as_text=True)
    )
    form = registration_data("Alice")
    form["csrf_token"] = register_token
    assert client.post("/register", data=form).status_code == 302

    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 400

    logout_token = csrf_token_from(client.get("/").get_data(as_text=True))
    assert client.post(
        "/logout",
        data={"csrf_token": logout_token},
    ).status_code == 302
    assert client.get("/dashboard").status_code == 302


def test_login_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The sixth failed login from one IP within a minute returns HTTP 429."""
    create_user(rate_limited_app, "Alice")
    client = rate_limited_app.test_client()
    form = {"email": email_for("Alice"), "password": "wrong-password"}

    first_responses = [client.post("/login", data=form) for _ in range(5)]
    limited_response = client.post("/login", data=form)

    assert [response.status_code for response in first_responses] == [401] * 5
    assert limited_response.status_code == 429
    assert "Retry-After" in limited_response.headers


def test_registration_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The fourth registration attempt from one IP within an hour returns HTTP 429."""
    client = rate_limited_app.test_client()
    invalid_form = registration_data("Alice")
    invalid_form["confirm_password"] = "different-password"

    first_responses = [
        client.post("/register", data=invalid_form)
        for _ in range(3)
    ]
    limited_response = client.post("/register", data=invalid_form)

    assert [response.status_code for response in first_responses] == [400] * 3
    assert limited_response.status_code == 429


def test_bug_report_rate_limit_is_per_authenticated_user(
    rate_limited_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """One user's report limit does not consume another user's allowance."""
    create_user(rate_limited_app, "Alice")
    create_user(rate_limited_app, "Bob")
    alice_client = rate_limited_app.test_client()
    bob_client = rate_limited_app.test_client()
    login_as(alice_client, "Alice")
    login_as(bob_client, "Bob")

    def successful_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        return None

    monkeypatch.setattr(report_service, "send_bug_report", successful_delivery)

    alice_responses = [
        alice_client.post(
            "/reports/bug",
            data={
                "description": "A repeated but separately keyed report.",
                "idempotency_key": f"{index:064x}",
            },
        )
        for index in range(3)
    ]
    alice_limited = alice_client.post(
        "/reports/bug",
        data={
            "description": "This report exceeds Alice's allowance.",
            "idempotency_key": f"{99:064x}",
        },
    )
    bob_response = bob_client.post(
        "/reports/bug",
        data={
            "description": "Bob still has an independent allowance.",
            "idempotency_key": f"{100:064x}",
        },
    )

    assert [response.status_code for response in alice_responses] == [302] * 3
    assert alice_limited.status_code == 429
    assert bob_response.status_code == 302
    with rate_limited_app.app_context():
        assert BugReport.query.count() == 4


def test_public_prediction_api_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The sixty-first prediction request from one IP returns HTTP 429."""
    client = rate_limited_app.test_client()

    statuses = [
        client.get("/api/predictions").status_code
        for _ in range(61)
    ]

    assert statuses[:60] == [200] * 60
    assert statuses[60] == 429


def test_public_stock_search_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The thirty-first stock-list search within a minute returns HTTP 429.

    Args:
        rate_limited_app: Isolated Flask app with rate limiting enabled.

    Returns:
        None. The assertions verify the configured public search allowance.
    """
    client = rate_limited_app.test_client()

    statuses = [
        client.get("/stocks?q=aapl").status_code
        for _ in range(31)
    ]

    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429


def test_responses_include_browser_security_headers(app: Flask) -> None:
    """Normal responses include clickjacking, MIME, CSP, and privacy headers."""
    response = app.test_client().get("/")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert "camera=()" in response.headers["Permissions-Policy"]
    assert "Strict-Transport-Security" not in response.headers


def test_https_mode_adds_hsts_and_secure_session_cookie() -> None:
    """Production HTTPS mode adds HSTS and all secure session-cookie attributes."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=False,
        HTTPS_SECURITY_ENABLED=True,
    )
    create_user(application, "Alice")

    response = application.test_client().post(
        "/login",
        data={"email": email_for("Alice"), "password": DEFAULT_PASSWORD},
    )
    cookie_header = response.headers["Set-Cookie"]

    assert response.status_code == 302
    assert response.headers["Strict-Transport-Security"] == (
        "max-age=31536000; includeSubDomains"
    )
    assert "Secure" in cookie_header
    assert "HttpOnly" in cookie_header
    assert "SameSite=Lax" in cookie_header
