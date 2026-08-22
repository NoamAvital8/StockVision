from __future__ import annotations

from urllib.parse import quote

import pytest
from flask import Flask
from flask.testing import FlaskClient

from website import db
from website.models import AdminUser, User

from .helpers import DEFAULT_PASSWORD, create_user, email_for, login_as


def test_password_is_hashed_and_never_rendered(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Stored and rendered user data never exposes the plaintext password."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    dashboard = client.get("/dashboard")

    assert dashboard.status_code == 200
    assert DEFAULT_PASSWORD not in dashboard.get_data(as_text=True)
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        assert user.password_hash != DEFAULT_PASSWORD
        assert user.check_password(DEFAULT_PASSWORD)


def test_login_normalizes_email_case(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A legitimate user can log in regardless of email-letter casing."""
    create_user(app, "Alice")

    response = client.post(
        "/login",
        data={
            "email": email_for("Alice").upper(),
            "password": DEFAULT_PASSWORD,
        },
    )

    assert response.status_code == 302
    assert client.get("/dashboard").status_code == 200


@pytest.mark.parametrize(
    "email_payload",
    [
        "' OR 1=1 --",
        "' OR '1'='1",
        "admin@example.com' --",
        "' UNION SELECT 1,2,3 --",
        '" OR "1"="1',
        "alice@example.com' OR 1=1 --",
        "' OR EXISTS(SELECT 1) --",
        "'; DROP TABLE user; --@example.com",
    ],
)
def test_sql_injection_style_login_emails_are_rejected(
    app: Flask,
    client: FlaskClient,
    email_payload: str,
) -> None:
    """SQL-injection-style emails remain data and return HTTP 401."""
    create_user(app, "Alice")

    response = client.post(
        "/login",
        data={
            "email": email_payload,
            "password": DEFAULT_PASSWORD,
        },
    )

    assert response.status_code == 401
    assert client.get("/dashboard").status_code == 302


@pytest.mark.parametrize(
    "password_payload",
    [
        "' OR 1=1 --",
        "' OR '1'='1",
        "' UNION SELECT password_hash FROM user --",
        "'; DROP TABLE user; --",
    ],
)
def test_sql_injection_style_passwords_are_rejected(
    app: Flask,
    client: FlaskClient,
    password_payload: str,
) -> None:
    """SQL-looking passwords cannot bypass password-hash verification."""
    create_user(app, "Alice")

    response = client.post(
        "/login",
        data={
            "email": email_for("Alice"),
            "password": password_payload,
        },
    )

    assert response.status_code == 401
    assert client.get("/dashboard").status_code == 302
    with app.app_context():
        assert User.query.count() == 1


@pytest.mark.parametrize(
    "symbol_payload",
    [
        "' OR 1=1 --",
        "AAPL'OR'1'='1",
        "' UNION SELECT 1 --",
        "'; DROP TABLE watchlist; --",
    ],
)
def test_sql_injection_style_symbols_are_rejected_before_database_writes(
    app: Flask,
    client: FlaskClient,
    symbol_payload: str,
) -> None:
    """SQL-looking stock symbols return HTTP 400 and create no database rows."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    request_response = client.post(
        "/symbols/request",
        data={"symbol": symbol_payload},
    )
    watchlist_response = client.post(
        f"/watchlist/{quote(symbol_payload, safe='')}/add",
    )

    assert request_response.status_code == 400
    assert watchlist_response.status_code == 400
    with app.app_context():
        user = User.query.one()
        assert user.watchlist_items == []
        assert user.symbol_requests == []


def test_sql_injection_style_admin_email_remains_an_exact_lookup(
    app: Flask,
    client: FlaskClient,
) -> None:
    """An admin email payload cannot alter the query or promote another user."""
    root = create_user(app, "Root")
    alice = create_user(app, "Alice")
    with app.app_context():
        db.session.add(AdminUser(user_id=root.id, email=root.email))
        db.session.commit()
        admin_count_before = AdminUser.query.count()
    login_as(client, "Root")

    response = client.post(
        "/admin/users/add",
        data={"email": "alice@example.com'OR'1'='1"},
    )

    assert response.status_code == 404
    with app.app_context():
        assert AdminUser.query.filter_by(email=alice.email).first() is None
        assert AdminUser.query.count() == admin_count_before


def test_tampered_session_cookie_cannot_authenticate(
    client: FlaskClient,
) -> None:
    """A forged Flask session cookie receives the HTTP 302 login redirect."""
    client.set_cookie("session", "tampered-and-unsigned")

    response = client.get("/dashboard")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


@pytest.mark.parametrize(
    "path",
    [
        "/watchlist/AAPL/add",
        "/watchlist/AAPL/remove",
        "/symbols/request",
        "/reports/bug",
        "/logout",
        "/admin/symbols/add",
        "/admin/symbols/AAPL/remove",
        "/admin/users/add",
        "/admin/users/1/remove",
        "/admin/bug-reports/1/fixed",
    ],
)
def test_state_changing_routes_reject_get_requests(
    client: FlaskClient,
    path: str,
) -> None:
    """State-changing form endpoints reject GET requests with HTTP 405."""
    response = client.get(path)

    assert response.status_code == 405


def test_api_errors_do_not_leak_internal_exception_text(
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A service exception returns HTTP 503 without exposing internal details."""
    from website.services import stock_service

    def fail_with_sensitive_text(
        symbol: str,
        period: str,
        interval: str,
    ) -> dict[str, object]:
        raise RuntimeError("database-password=do-not-leak")

    monkeypatch.setattr(stock_service, "history_payload", fail_with_sensitive_text)

    response = client.get("/api/stocks/AAPL/history")
    body = response.get_data(as_text=True)

    assert response.status_code == 503
    assert response.content_type.startswith("application/json")
    assert "database-password" not in body
    assert response.get_json()["error"] == "history_unavailable"
