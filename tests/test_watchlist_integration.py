from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import db
from website.models import User, Watchlist
from website.services import stock_service

from .helpers import compact_stock, create_user, email_for, login_as


def test_authenticated_user_can_add_stock(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A signed-in user can persist a valid stock in their watchlist."""
    user = create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post("/watchlist/AAPL/add")

    # checks that a signed-in user can add a stock to his watchlist
    assert response.status_code == 302
    with app.app_context():
        item = Watchlist.query.filter_by(
            user_id=user.id,
            stock_symbol="AAPL",
        ).one()
        assert item.stock_symbol == "AAPL"


def test_duplicate_watchlist_addition_is_idempotent(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Adding the same stock twice succeeds without creating duplicates."""
    user = create_user(app, "Alice")
    login_as(client, "Alice")

    first = client.post("/watchlist/AAPL/add")
    second = client.post("/watchlist/AAPL/add")

    # checks a stock can't be added twice
    assert first.status_code == 302
    assert second.status_code == 302
    with app.app_context():
        assert Watchlist.query.filter_by(
            user_id=user.id,
            stock_symbol="AAPL",
        ).count() == 1


def test_authenticated_user_can_remove_stock(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A signed-in user can remove an existing stock from their watchlist."""
    user = create_user(app, "Alice")
    with app.app_context():
        # adds "APPL" to watchlist
        db.session.add(Watchlist(user_id=user.id, stock_symbol="AAPL"))
        db.session.commit()
    login_as(client, "Alice")

    # removes APPL from watchlist
    response = client.post("/watchlist/AAPL/remove")

    assert response.status_code == 302
    # checks "APPL" is not in the watchlist
    with app.app_context():
        assert Watchlist.query.filter_by(
            user_id=user.id,
            stock_symbol="AAPL",
        ).count() == 0


def test_removing_missing_watchlist_stock_returns_not_found(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Removing a stock that is not owned by the user returns HTTP 404."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    # we have no stocks in the watch list, so
    # we can't remove any, should return 404 error code
    response = client.post("/watchlist/AAPL/remove")

    assert response.status_code == 404


def test_invalid_watchlist_symbol_returns_bad_request(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Malformed watchlist symbols are rejected with HTTP 400."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    # 400 Bad Request
    # these names do not exist so, 400 error code
    add_response = client.post("/watchlist/---/add")
    remove_response = client.post("/watchlist/---/remove")

    assert add_response.status_code == 400
    assert remove_response.status_code == 400


def test_anonymous_watchlist_mutations_redirect_to_login(
    client: FlaskClient,
) -> None:
    """Anonymous add and remove attempts receive HTTP 302 login redirects."""
    # we haven't loged-in yet, so we can't add or remove stocks
    add_response = client.post("/watchlist/AAPL/add")
    remove_response = client.post("/watchlist/AAPL/remove")

    assert add_response.status_code == 302
    assert remove_response.status_code == 302
    assert "/login" in add_response.headers["Location"]
    assert "/login" in remove_response.headers["Location"]


def test_users_cannot_remove_each_others_watchlist_items(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A different user receives HTTP 404 and cannot delete another watchlist."""
    alice = create_user(app, "Alice")
    create_user(app, "Bob")
    with app.app_context():
        db.session.add(Watchlist(user_id=alice.id, stock_symbol="AAPL"))
        db.session.commit()
    login_as(client, "Bob")

    response = client.post("/watchlist/AAPL/remove")

    assert response.status_code == 404
    with app.app_context():
        assert Watchlist.query.filter_by(
            user_id=alice.id,
            stock_symbol="AAPL",
        ).count() == 1


def test_dashboard_only_displays_current_users_watchlist(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """The dashboard renders only stocks owned by the authenticated user."""
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
    with app.app_context():
        db.session.add_all(
            [
                Watchlist(user_id=alice.id, stock_symbol="AAPL"),
                Watchlist(user_id=bob.id, stock_symbol="MSFT"),
            ]
        )
        db.session.commit()
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)
    login_as(client, "Alice")

    response = client.get("/dashboard")
    html = response.get_data(as_text=True)

    # checks that when we loged as ALice we
    # do not see the watchlist of Bob, only of Alice
    assert response.status_code == 200
    assert "AAPL Test Company" in html
    assert "MSFT Test Company" not in html


def test_watchlist_item_persists_across_requests(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """A committed watchlist item remains available on a later request."""
    create_user(app, "Alice")
    monkeypatch.setattr(stock_service, "build_compact_summary", compact_stock)
    login_as(client, "Alice")
    assert client.post("/watchlist/AAPL/add").status_code == 302

    dashboard = client.get("/dashboard")

    # diffrent logins, same stocks should apper
    assert dashboard.status_code == 200
    assert "AAPL Test Company" in dashboard.get_data(as_text=True)
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        assert len(user.watchlist_items) == 1
