from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from website import db
from website.models import User, utc_now


DEFAULT_PASSWORD = "StrongPass123!"


def email_for(name: str) -> str:
    """Return a deterministic test email for a short user name."""
    return f"{name.strip().lower()}@example.com"


def registration_data(name: str) -> dict[str, str]:
    """Build a valid registration form for the named test user."""
    return {
        "username": name,
        "email": email_for(name),
        "password": DEFAULT_PASSWORD,
        "confirm_password": DEFAULT_PASSWORD,
    }


def create_user(app: Flask, name: str, verified: bool = True) -> User:
    """Persist and return a test user with a known verification state.

    Args:
        app: Isolated Flask application that owns the test database.
        name: Username used to derive the deterministic test email.
        verified: Whether the account starts with confirmed email ownership.

    Returns:
        Detached persisted user with the shared known test password.
    """
    with app.app_context():
        user = User(
            username=name,
            email=email_for(name),
            email_verified_at=utc_now() if verified else None,
        )
        user.set_password(DEFAULT_PASSWORD)
        db.session.add(user)
        db.session.commit()
        db.session.refresh(user)
        db.session.expunge(user)
        return user


def login_as(client: FlaskClient, name: str) -> TestResponse:
    """Log in a named test user and return the HTTP response."""
    return client.post(
        "/login",
        data={"email": email_for(name), "password": DEFAULT_PASSWORD},
    )


def compact_stock(name: str) -> dict[str, object]:
    """Return deterministic dashboard data for a stock symbol."""
    symbol = name.strip().upper()
    return {
        "symbol": symbol,
        "company_name": f"{symbol} Test Company",
        "price": {
            "display": "$100.00",
            "change_class": "positive",
            "change_display": "+1.00 (+1.00%)",
        },
        "data_source": "test",
        "is_local_symbol": True,
    }
