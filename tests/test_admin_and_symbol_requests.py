from __future__ import annotations

import sys
import uuid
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
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": f"admin-symbol-{uuid.uuid4().hex}",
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


def test_regular_requests_are_grouped_with_requester_names_and_emails(app, client):
    request_data = {
        "symbol": "EXMPL",
        "company_name": "EXMPL Test Corporation",
    }
    login(client, "dana@example.com")
    assert client.get("/admin/").status_code == 403
    client.post("/symbols/request", data=request_data)
    client.post("/symbols/request", data=request_data)
    client.post("/logout")

    login(client, "amit@example.com")
    client.post(
        "/symbols/request",
        data={
            "symbol": "exmpl",
            "company_name": "exmpl test corporation",
        },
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


@pytest.mark.parametrize(
    ("data", "expected_status"),
    [
        ({"symbol": "", "company_name": ""}, 400),
        ({"symbol": "", "company_name": "EXMPL Test Corporation"}, 400),
        ({"symbol": "EXMPL", "company_name": ""}, 400),
        ({"symbol": "EXMPL", "company_name": "Wrong Corporation"}, 422),
    ],
)
def test_symbol_request_rejects_empty_partial_and_mismatched_pairs(
    app,
    client,
    data,
    expected_status,
):
    """A request must contain the exact official company-name/symbol pair.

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


def test_admin_can_approve_remove_symbols_and_promote_another_user(
    app,
    client,
    monkeypatch,
):
    login(client, "dana@example.com")
    client.post(
        "/symbols/request",
        data={
            "symbol": "EXMPL",
            "company_name": "EXMPL Test Corporation",
        },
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
        approved_request = SymbolRequest.query.filter_by(symbol="EXMPL").one()
        assert approved_request.status == "approved"
        assert approved_request.resolved_at is not None
        assert "אומת" in approved_request.resolution_note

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


def test_admin_rejects_pending_requests_with_visible_reason(app, client):
    """Rejecting a group preserves user history and permits a new request."""
    login(client, "dana@example.com")
    request_data = {
        "symbol": "EXMPL",
        "company_name": "EXMPL Test Corporation",
    }
    assert client.post("/symbols/request", data=request_data).status_code == 302
    client.post("/logout")
    login(client, PRIMARY_ADMIN_EMAIL)

    response = client.post(
        "/admin/symbol-requests/EXMPL/reject",
        data={"resolution_note": "הסימול עדיין אינו מתאים לכיסוי המודלים."},
    )

    assert response.status_code == 302
    with app.app_context():
        request_row = SymbolRequest.query.one()
        assert request_row.status == "rejected"
        assert request_row.resolved_at is not None
        assert "אינו מתאים" in request_row.resolution_note
    client.post("/logout")
    login(client, "dana@example.com")
    account_html = client.get("/account").get_data(as_text=True)
    assert "נדחתה" in account_html
    assert "אינו מתאים" in account_html
    assert client.post("/symbols/request", data=request_data).status_code == 302
    with app.app_context():
        request_row = SymbolRequest.query.one()
        assert request_row.status == "pending"
        assert request_row.resolution_note is None


def test_admin_rejection_has_defined_negative_statuses(app, client):
    """Missing/oversized/nonexistent rejection operations fail safely."""
    login(client, PRIMARY_ADMIN_EMAIL)
    assert client.post(
        "/admin/symbol-requests/EXMPL/reject",
        data={"resolution_note": ""},
    ).status_code == 400
    assert client.post(
        "/admin/symbol-requests/EXMPL/reject",
        data={"resolution_note": "x" * 501},
    ).status_code == 400
    assert client.post(
        "/admin/symbol-requests/EXMPL/reject",
        data={"resolution_note": "No pending rows"},
    ).status_code == 404


def test_admin_rejection_is_rate_limited(app, client):
    """The twenty-first rejection attempt in one minute returns HTTP 429."""
    login(client, PRIMARY_ADMIN_EMAIL)
    for _ in range(20):
        assert client.post(
            "/admin/symbol-requests/EXMPL/reject",
            data={"resolution_note": "No pending rows"},
        ).status_code == 404

    limited = client.post(
        "/admin/symbol-requests/EXMPL/reject",
        data={"resolution_note": "No pending rows"},
    )
    assert limited.status_code == 429
    assert limited.headers["Retry-After"]
