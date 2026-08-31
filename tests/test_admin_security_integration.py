from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch
from werkzeug.test import TestResponse

from website import db
from website.models import (
    AdminUser,
    ManagedSymbol,
    SymbolCatalog,
    User,
    utc_now,
)
from website.services import symbol_service

from .helpers import DEFAULT_PASSWORD, create_user, email_for, login_as


PRIMARY_ADMIN_EMAIL = "primary-admin@example.com"


def company_name_for(name: str) -> str:
    """Return the deterministic catalog company name for a test symbol.

    Args:
        name: Test stock symbol.

    Returns:
        The company name stored by ``add_catalog_symbol``.
    """
    return f"{name.strip().upper()} Test Corporation"


def add_catalog_symbol(app: Flask, name: str) -> SymbolCatalog:
    """Add an eligible US-listed symbol to the isolated test catalog."""
    symbol = name.strip().upper()
    with app.app_context():
        record = SymbolCatalog(
            symbol=symbol,
            security_name=company_name_for(symbol),
            exchange="NASDAQ",
            is_us_listed=True,
            is_test_issue=False,
            verification_source="nasdaq_trader",
        )
        db.session.add(record)
        db.session.commit()
        db.session.refresh(record)
        db.session.expunge(record)
        return record


def yahoo_history_exists(name: str) -> bool:
    """Return a successful deterministic Yahoo verification result."""
    return bool(name.strip())


def yahoo_history_missing(name: str) -> bool:
    """Return a deterministic result representing missing Yahoo history."""
    return False


def create_primary_admin_user(app: Flask) -> User:
    """Create the registered account matching the configured primary admin."""
    with app.app_context():
        user = User(
            username="PrimaryAdmin",
            email=PRIMARY_ADMIN_EMAIL,
            email_verified_at=utc_now(),
        )
        user.set_password(DEFAULT_PASSWORD)
        db.session.add(user)
        db.session.flush()
        db.session.add(AdminUser(user_id=user.id, email=user.email))
        db.session.commit()
        db.session.refresh(user)
        db.session.expunge(user)
        return user


def login_with_email(client: FlaskClient, email: str) -> TestResponse:
    """Log in with a specific email and the shared test password."""
    return client.post(
        "/login",
        data={"email": email, "password": DEFAULT_PASSWORD},
    )


def test_primary_admin_can_manage_symbol_and_promote_user(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """The primary admin can add/remove a symbol and promote a registered user."""
    create_primary_admin_user(app)
    create_user(app, "Alice")
    add_catalog_symbol(app, "EXMPL")
    monkeypatch.setattr(
        symbol_service,
        "verify_symbol_has_history",
        yahoo_history_exists,
    )
    assert login_with_email(client, PRIMARY_ADMIN_EMAIL).status_code == 302

    add_symbol = client.post(
        "/admin/symbols/add",
        data={
            "symbol": "EXMPL",
            "company_name": company_name_for("EXMPL"),
        },
    )
    assert add_symbol.status_code == 302
    with app.app_context():
        added_symbol = db.session.get(ManagedSymbol, "EXMPL")
        catalog_symbol = db.session.get(SymbolCatalog, "EXMPL")
        assert added_symbol is not None
        assert added_symbol.is_active is True
        assert catalog_symbol is not None
        assert catalog_symbol.verification_source == "yfinance"
        assert catalog_symbol.last_verified_at is not None

    promote = client.post(
        "/admin/users/add",
        data={"email": email_for("Alice")},
    )
    assert promote.status_code == 302
    with app.app_context():
        alice = User.query.filter_by(email=email_for("Alice")).one()
        assert AdminUser.query.filter_by(email=alice.email).one()
        assert alice.is_admin is True

    remove_symbol = client.post("/admin/symbols/EXMPL/remove")
    assert remove_symbol.status_code == 302
    with app.app_context():
        removed_symbol = db.session.get(ManagedSymbol, "EXMPL")
        assert removed_symbol is not None
        assert removed_symbol.is_active is False


def test_anonymous_admin_access_redirects_to_login(
    client: FlaskClient,
) -> None:
    """Anonymous administrator requests receive the HTTP 302 login redirect."""
    # Anonymous person can't do the administrator requests
    # so if he tries to, we do not allow it and redirect him to
    # the log in page -> so 302 code
    get_response = client.get("/admin/")
    post_response = client.post("/admin/symbols/add", data={"symbol": "EXMPL"})

    assert get_response.status_code == 302
    assert post_response.status_code == 302
    assert "/login" in get_response.headers["Location"]
    assert "/login" in post_response.headers["Location"]


@pytest.mark.parametrize(
    ("method", "path", "data"),
    [
        ("get", "/admin/", {}),
        ("post", "/admin/notifications/buy-signals/push", {}),
        ("post", "/admin/symbols/add", {"symbol": "EXMPL"}),
        ("post", "/admin/symbols/EXMPL/remove", {}),
        ("post", "/admin/users/add", {"email": "target@example.com"}),
        ("post", "/admin/users/999/remove", {}),
    ],
)
def test_regular_user_is_forbidden_from_all_admin_routes(
    app: Flask,
    client: FlaskClient,
    method: str,
    path: str,
    data: dict[str, str],
) -> None:
    """Every administrator endpoint returns HTTP 403 to a regular user."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.open(path, method=method.upper(), data=data)

    # 403 Forbidden -> understands your request but refuses to authorize it
    assert response.status_code == 403


def test_admin_rejects_invalid_symbol(
    app: Flask,
    client: FlaskClient,
) -> None:
    """An administrator receives HTTP 400 for a malformed stock symbol."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    # the admin tries to add and remove an invalid stock
    # so should return a HTTP status code 400 Bad Request
    add_response = client.post(
        "/admin/symbols/add",
        data={"symbol": "---", "company_name": "Invalid Corporation"},
    )
    remove_response = client.post("/admin/symbols/---/remove")

    assert add_response.status_code == 400
    assert remove_response.status_code == 400


def test_admin_rejects_duplicate_active_symbol(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Adding an already active symbol returns HTTP 409."""
    # 409 - conflict error
    create_primary_admin_user(app)
    add_catalog_symbol(app, "EXMPL")
    with app.app_context():
        existing = db.session.get(ManagedSymbol, "EXMPL")
        if existing is None:
            db.session.add(ManagedSymbol(symbol="EXMPL", is_active=True))
        else:
            existing.is_active = True
        db.session.commit()
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/symbols/add",
        data={
            "symbol": "EXMPL",
            "company_name": company_name_for("EXMPL"),
        },
    )

    # we try to add the same stock twice
    assert response.status_code == 409


def test_admin_rejects_symbol_missing_from_catalog(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A well-formed symbol outside the US catalog returns HTTP 422."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/symbols/add",
        data={"symbol": "EXMPL", "company_name": "Unknown Corporation"},
    )

    assert response.status_code == 422
    with app.app_context():
        assert db.session.get(ManagedSymbol, "EXMPL") is None


def test_admin_rejects_catalog_symbol_without_yahoo_history(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A catalog symbol without recent Yahoo prices returns HTTP 422."""
    create_primary_admin_user(app)
    add_catalog_symbol(app, "EXMPL")
    monkeypatch.setattr(
        symbol_service,
        "verify_symbol_has_history",
        yahoo_history_missing,
    )
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/symbols/add",
        data={
            "symbol": "EXMPL",
            "company_name": company_name_for("EXMPL"),
        },
    )

    assert response.status_code == 422
    with app.app_context():
        assert db.session.get(ManagedSymbol, "EXMPL") is None
        catalog = db.session.get(SymbolCatalog, "EXMPL")
        assert catalog.last_verified_at is None


def test_admin_reports_yahoo_verification_unavailable(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A Yahoo outage during symbol verification returns HTTP 503."""
    create_primary_admin_user(app)
    add_catalog_symbol(app, "EXMPL")

    def unavailable(name: str) -> bool:
        raise symbol_service.SymbolVerificationUnavailable(name)

    monkeypatch.setattr(symbol_service, "verify_symbol_has_history", unavailable)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/symbols/add",
        data={
            "symbol": "EXMPL",
            "company_name": company_name_for("EXMPL"),
        },
    )

    assert response.status_code == 503
    with app.app_context():
        assert db.session.get(ManagedSymbol, "EXMPL") is None


def test_admin_removing_unknown_symbol_returns_not_found(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Removing a valid symbol that is not active returns HTTP 404."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post("/admin/symbols/NOTHERE/remove")

    assert response.status_code == 404


def test_admin_removing_symbol_twice_returns_not_found(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The second removal of an already inactive symbol returns HTTP 404."""
    create_primary_admin_user(app)
    with app.app_context():
        db.session.add(ManagedSymbol(symbol="EXMPL", is_active=True))
        db.session.commit()
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    first = client.post("/admin/symbols/EXMPL/remove")
    second = client.post("/admin/symbols/EXMPL/remove")

    assert first.status_code == 302
    assert second.status_code == 404
    with app.app_context():
        symbol = db.session.get(ManagedSymbol, "EXMPL")
        assert symbol is not None
        assert symbol.is_active is False


@pytest.mark.parametrize(
    ("email", "expected_status"),
    [
        ("not-an-email", 400),
        ("missing@example.com", 404),
    ],
)
def test_admin_promotion_rejects_invalid_or_unknown_user(
    app: Flask,
    client: FlaskClient,
    email: str,
    expected_status: int,
) -> None:
    """Malformed and unregistered promotion targets return 400 or 404."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post("/admin/users/add", data={"email": email})

    assert response.status_code == expected_status


def test_admin_promotion_rejects_existing_admin(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Promoting an existing administrator returns HTTP 409."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/users/add",
        data={"email": PRIMARY_ADMIN_EMAIL},
    )

    # we created an admin and tried to upgrade him to
    # an admin, should return a 409 error
    assert response.status_code == 409


def test_removing_unknown_admin_returns_not_found(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Removing an administrator ID that does not exist returns HTTP 404."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)

    response = client.post("/admin/users/999999/remove")

    assert response.status_code == 404


def test_primary_admin_cannot_be_removed(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The protected primary administrator record returns HTTP 403 on removal."""
    create_primary_admin_user(app)
    login_with_email(client, PRIMARY_ADMIN_EMAIL)
    with app.app_context():
        admin_id = AdminUser.query.filter_by(email=PRIMARY_ADMIN_EMAIL).one().id

    response = client.post(f"/admin/users/{admin_id}/remove")

    assert response.status_code == 403


def test_admin_cannot_remove_own_access(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A non-primary administrator receives HTTP 403 when removing itself."""
    alice = create_user(app, "Alice")
    with app.app_context():
        record = AdminUser(user_id=alice.id, email=alice.email)
        db.session.add(record)
        db.session.commit()
        record_id = record.id
    login_as(client, "Alice")

    response = client.post(f"/admin/users/{record_id}/remove")

    assert response.status_code == 403
