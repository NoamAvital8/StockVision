from __future__ import annotations

from sqlalchemy import inspect

from website import db


def test_create_app_returns_a_configured_flask_app(app):
    assert app.config["TESTING"] is True
    assert app.config["LIVE_PREDICTIONS_ENABLED"] is False


def test_database_tables_are_created(app):
    with app.app_context():
        tables = inspect(db.engine).get_table_names()

    for table in (
        "user",
        "watchlist",
        "admin_user",
        "managed_symbol",
        "stock_notification",
        "symbol_catalog",
        "symbol_request",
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


def test_status_endpoint_loads(client):
    assert client.get("/status").status_code == 200


def test_static_stylesheet_is_served(client):
    assert client.get("/static/css/style.css").status_code == 200
