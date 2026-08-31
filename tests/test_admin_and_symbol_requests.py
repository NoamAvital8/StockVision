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
    SymbolCatalog,
    SymbolRequest,
    User,
    utc_now,
)
from website.services import symbol_service


PRIMARY_ADMIN_EMAIL = "primary-admin@example.com"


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
        primary_admin = None
        for username, email in (
            ("Noam", PRIMARY_ADMIN_EMAIL),
            ("Dana", "dana@example.com"),
            ("Amit", "amit@example.com"),
        ):
            user = User(
                username=username,
                email=email,
                email_verified_at=utc_now(),
            )
            user.set_password("secret123")
            db.session.add(user)
            if email == PRIMARY_ADMIN_EMAIL:
                primary_admin = user
        db.session.flush()
        assert primary_admin is not None
        db.session.add(
            AdminUser(
                user_id=primary_admin.id,
                email=primary_admin.email,
            )
        )
        db.session.add(
            SymbolCatalog(
                symbol="EXMPL",
                security_name="EXMPL Test Corporation",
                exchange="NASDAQ",
                is_us_listed=True,
                is_test_issue=False,
                verification_source="nasdaq_trader",
            )
        )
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
    assert "שלח התראות BUY מהריצה האחרונה" not in html


def test_regular_requests_are_grouped_with_requester_names_and_emails(app, client):
    request_data = {"symbol": "EXMPL"}
    login(client, "dana@example.com")
    assert client.get("/admin/").status_code == 403
    client.post("/symbols/request", data=request_data)
    client.post("/symbols/request", data=request_data)
    client.post("/logout")

    login(client, "amit@example.com")
    client.post(
        "/symbols/request",
        data={"symbol": "exmpl"},
    )
    client.post("/logout")

    with app.app_context():
        assert SymbolRequest.query.filter_by(symbol="EXMPL").count() == 2
        assert {
            row.company_name
            for row in SymbolRequest.query.filter_by(symbol="EXMPL").all()
        } == {"EXMPL Test Corporation"}

    login(client, PRIMARY_ADMIN_EMAIL)
    response = client.get("/admin/")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "EXMPL" in html
    assert "EXMPL Test Corporation" in html
    assert "2 בקשות" in html
    assert "Dana" in html
    assert "dana@example.com" in html
    assert "Amit" in html
    assert "amit@example.com" in html
    assert 'action="/admin/symbols/EXMPL/requests/reject"' in html
    assert ">מחק</button>" in html


def test_admin_can_reject_and_delete_grouped_symbol_requests(app, client):
    """Rejecting a grouped offer deletes all request rows without activation."""
    for email in ("dana@example.com", "amit@example.com"):
        login(client, email)
        response = client.post("/symbols/request", data={"symbol": "EXMPL"})
        assert response.status_code == 302
        client.post("/logout")

    login(client, PRIMARY_ADMIN_EMAIL)
    response = client.post(
        "/admin/symbols/EXMPL/requests/reject",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "הבקשות להוספת EXMPL נדחו ונמחקו." in response.get_data(as_text=True)
    with app.app_context():
        assert SymbolRequest.query.filter_by(symbol="EXMPL").count() == 0
        assert db.session.get(ManagedSymbol, "EXMPL") is None


def test_symbol_request_rejection_is_admin_only_and_missing_safe(app, client):
    """Non-admins are forbidden and a repeated rejection returns not found."""
    login(client, "dana@example.com")
    client.post("/symbols/request", data={"symbol": "EXMPL"})

    forbidden = client.post("/admin/symbols/EXMPL/requests/reject")

    assert forbidden.status_code == 403
    with app.app_context():
        assert SymbolRequest.query.filter_by(symbol="EXMPL").count() == 1

    client.post("/logout")
    login(client, PRIMARY_ADMIN_EMAIL)
    assert client.post("/admin/symbols/EXMPL/requests/reject").status_code == 302
    assert client.post("/admin/symbols/EXMPL/requests/reject").status_code == 404


@pytest.mark.parametrize(
    ("data", "expected_status"),
    [
        ({"symbol": ""}, 400),
        ({"symbol": "---"}, 400),
        ({"symbol": "UNKNOWN"}, 422),
    ],
)
def test_symbol_request_rejects_empty_malformed_and_unknown_symbols(
    app,
    client,
    data,
    expected_status,
):
    """A request must contain one exact symbol from the official catalog.

    Args:
        app: Isolated Flask application that owns the test database.
        client: Flask test client used to submit the request.
        data: Incomplete or mismatched request form.
        expected_status: HTTP error status expected from validation.

    Returns:
        None. The assertions verify rejection without a database write.
    """
    login(client, "dana@example.com")

    response = client.post("/symbols/request", data=data)

    assert response.status_code == expected_status
    with app.app_context():
        assert SymbolRequest.query.count() == 0


def test_symbol_request_form_and_persistence_are_symbol_only(app, client):
    """Resolve the canonical company automatically without a client name field."""
    login(client, "dana@example.com")

    page = client.get("/stocks")
    response = client.post(
        "/symbols/request",
        data={"symbol": "exmpl", "company_name": "Untrusted Client Name"},
    )

    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert 'name="company_name"' not in html
    assert html.count('name="symbol"') == 1
    assert response.status_code == 302
    with app.app_context():
        stored = SymbolRequest.query.filter_by(
            user_id=User.query.filter_by(email="dana@example.com").one().id,
            symbol="EXMPL",
        ).one()
        assert stored.company_name == "EXMPL Test Corporation"


def test_symbol_request_has_atomic_ten_pending_request_quota(app, client):
    """The eleventh distinct pending request returns 429 without a write."""
    with app.app_context():
        user = User.query.filter_by(email="dana@example.com").one()
        for index in range(10):
            symbol = f"RQ{index}"
            name = f"Request Quota Company {index}"
            db.session.add(
                SymbolCatalog(
                    symbol=symbol,
                    security_name=name,
                    exchange="NASDAQ",
                    verification_source="nasdaq_trader",
                )
            )
            db.session.add(
                SymbolRequest(
                    user_id=user.id,
                    symbol=symbol,
                    company_name=name,
                )
            )
        db.session.commit()
    login(client, "dana@example.com")

    response = client.post("/symbols/request", data={"symbol": "EXMPL"})

    assert response.status_code == 429
    with app.app_context():
        user = User.query.filter_by(email="dana@example.com").one()
        assert SymbolRequest.query.filter_by(user_id=user.id).count() == 10
        assert SymbolRequest.query.filter_by(
            user_id=user.id,
            symbol="EXMPL",
        ).count() == 0


def test_admin_can_approve_remove_symbols_and_promote_another_user(
    app,
    client,
    monkeypatch,
):
    login(client, "dana@example.com")
    client.post(
        "/symbols/request",
        data={"symbol": "EXMPL"},
    )
    client.post("/logout")
    monkeypatch.setattr(
        symbol_service,
        "verify_symbol_has_history",
        yahoo_history_exists,
    )

    login(client, PRIMARY_ADMIN_EMAIL)
    client.post(
        "/admin/symbols/add",
        data={
            "symbol": "EXMPL",
            "company_name": "EXMPL Test Corporation",
        },
    )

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
