from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import inspect

from website import db

from .helpers import create_user, login_as


def test_create_app_returns_a_configured_flask_app(app):
    assert app.config["TESTING"] is True
    assert app.config["LIVE_PREDICTIONS_ENABLED"] is False


def test_database_tables_are_created(app: Flask) -> None:
    """Verify every current application model receives a database table.

    Args:
        app: Isolated Flask application fixture.

    Returns:
        None. Every required table name is asserted against SQLAlchemy metadata.
    """
    with app.app_context():
        tables = inspect(db.engine).get_table_names()

    for table in (
        "user",
        "watchlist",
        "buy_signal_subscription",
        "admin_user",
        "managed_symbol",
        "stock_notification",
        "symbol_catalog",
        "symbol_request",
        "bug_report",
        "account_token",
        "account_email_throttle",
        "chat_conversation",
        "chat_message",
        "chat_message_creation",
    ):
        assert table in tables


def test_live_prediction_thread_is_not_started_when_disabled(app):
    service = app.extensions["live_prediction_service"]
    assert service._thread is None


def test_home_page_loads(client):
    assert client.get("/").status_code == 200


def test_login_page_loads(client):
    assert client.get("/login").status_code == 200


def test_register_page_loads(client):
    assert client.get("/register").status_code == 200


def test_stocks_page_loads(client):
    assert client.get("/stocks").status_code == 200


def test_market_overview_page_loads(client):
    assert client.get("/market-overview").status_code == 200


def test_status_endpoint_loads(client: FlaskClient) -> None:
    """Verify the normal isolated profile reports all required data as ready.

    Args:
        client: Flask test client fixture.

    Returns:
        None. Readiness is 200 with healthy data and optional account email.
    """
    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["database"] == {"health": "healthy", "ready": True}
    assert payload["account_email"]["health"] == "optional"


def test_static_stylesheet_is_served(client):
    assert client.get("/static/css/style.css").status_code == 200


def test_chat_requires_authentication(client: FlaskClient) -> None:
    """An anonymous visitor cannot render any private-chat surface."""
    response = client.get("/chat")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_chat_page_loads_for_authenticated_user(app: Flask) -> None:
    """A verified user receives the bounded private-chat application shell."""
    user = create_user(app, "ChatSmokeUser")
    client = app.test_client()
    login_as(client, user.username)

    response = client.get("/chat")

    assert response.status_code == 200
    assert b"data-chat-app" in response.data
    assert b"data-chat-contact-search" in response.data
    assert response.headers["Cache-Control"].startswith("private, no-store")


def test_chat_static_assets_are_served(client: FlaskClient) -> None:
    """Ship the chat UI, live polling, and unread-notification assets."""
    for path in (
        "/static/css/chat.css",
        "/static/js/chat.js",
        "/static/js/chat_notifications.js",
    ):
        assert client.get(path).status_code == 200
