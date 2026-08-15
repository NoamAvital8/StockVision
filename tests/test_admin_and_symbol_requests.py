from __future__ import annotations

import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "stockvision_landing" / "web"
sys.path.insert(0, str(WEB_ROOT))

from website import create_app, db
from website.models import (
    AdminUser,
    ManagedSymbol,
    PRIMARY_ADMIN_EMAIL,
    SymbolCatalog,
    SymbolRequest,
    User,
)
from website.services import symbol_service


@pytest.fixture
def app():
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    with application.app_context():
        for username, email in (
            ("Noam", PRIMARY_ADMIN_EMAIL),
            ("Dana", "dana@example.com"),
            ("Amit", "amit@example.com"),
        ):
            user = User(username=username, email=email)
            user.set_password("secret123")
            db.session.add(user)
        db.session.commit()
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, email):
    return client.post(
        "/login",
        data={"email": email, "password": "secret123"},
    )


def yahoo_history_exists(name: str) -> bool:
    """Return a deterministic successful Yahoo verification."""
    return bool(name.strip())


def test_primary_admin_is_seeded_and_badged_in_the_top_navigation(app, client):
    with app.app_context():
        assert AdminUser.query.filter_by(email=PRIMARY_ADMIN_EMAIL).first() is not None

    login(client, PRIMARY_ADMIN_EMAIL)
    response = client.get("/admin/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "משתמש מנהל" in html
    assert "ניהול StockVision" in html


def test_regular_requests_are_grouped_with_requester_names_and_emails(app, client):
    login(client, "dana@example.com")
    assert client.get("/admin/").status_code == 403
    client.post("/symbols/request", data={"symbol": "EXMPL"})
    client.post("/symbols/request", data={"symbol": "EXMPL"})
    client.post("/logout")

    login(client, "amit@example.com")
    client.post("/symbols/request", data={"symbol": "exmpl"})
    client.post("/logout")

    with app.app_context():
        assert SymbolRequest.query.filter_by(symbol="EXMPL").count() == 2

    login(client, PRIMARY_ADMIN_EMAIL)
    response = client.get("/admin/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "EXMPL" in html
    assert "2 בקשות" in html
    assert "Dana" in html
    assert "dana@example.com" in html
    assert "Amit" in html
    assert "amit@example.com" in html


def test_admin_can_approve_remove_symbols_and_promote_another_user(
    app,
    client,
    monkeypatch,
):
    login(client, "dana@example.com")
    client.post("/symbols/request", data={"symbol": "EXMPL"})
    client.post("/logout")

    with app.app_context():
        db.session.add(
            SymbolCatalog(
                symbol="EXMPL",
                security_name="EXMPL Test Corporation",
                exchange="NASDAQ",
                is_us_listed=True,
                is_test_issue=False,
            )
        )
        db.session.commit()
    monkeypatch.setattr(
        symbol_service,
        "verify_symbol_has_history",
        yahoo_history_exists,
    )

    login(client, PRIMARY_ADMIN_EMAIL)
    client.post("/admin/symbols/add", data={"symbol": "EXMPL"})

    with app.app_context():
        managed = db.session.get(ManagedSymbol, "EXMPL")
        assert managed is not None
        assert managed.is_active
        assert SymbolRequest.query.filter_by(symbol="EXMPL").count() == 0

    stocks_page = client.get("/stocks").get_data(as_text=True)
    assert 'data-stock-symbol="EXMPL"' in stocks_page

    client.post("/admin/symbols/EXMPL/remove")
    with app.app_context():
        assert not db.session.get(ManagedSymbol, "EXMPL").is_active

    client.post("/admin/users/add", data={"email": "dana@example.com"})
    with app.app_context():
        assert AdminUser.query.filter_by(email="dana@example.com").first() is not None

    client.post("/logout")
    login(client, "dana@example.com")
    assert client.get("/admin/").status_code == 200
