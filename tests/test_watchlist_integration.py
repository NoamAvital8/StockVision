from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import db
from website.models import ManagedSymbol, User, Watchlist
from website.services import stock_service
from website.views import MAX_WATCHLIST_STOCKS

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


def test_twenty_first_watchlist_stock_is_rejected_with_limit_message(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A user with 20 watched stocks receives an error for a new stock.

    Args:
        app: Isolated Flask application using an in-memory database.
        client: Flask client used to submit the authenticated request.

    Returns:
        None. The assertions verify the limit message and persisted row count.
    """
    user = create_user(app, "Alice")
    existing_symbols = [f"TST{index}" for index in range(MAX_WATCHLIST_STOCKS)]
    with app.app_context():
        db.session.add_all(
            ManagedSymbol(symbol=symbol, is_active=True)
            for symbol in [*existing_symbols, "TST20"]
        )
        db.session.add_all(
            Watchlist(user_id=user.id, stock_symbol=symbol)
            for symbol in existing_symbols
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.post("/watchlist/TST20/add")

    assert response.status_code == 302
    with client.session_transaction() as session:
        assert ("error", "ניתן לעקוב אחר עד 20 מניות בלבד.") in session["_flashes"]
    with app.app_context():
        assert Watchlist.query.filter_by(user_id=user.id).count() == 20
        assert Watchlist.query.filter_by(
            user_id=user.id,
            stock_symbol="TST20",
        ).first() is None


def test_duplicate_watchlist_stock_remains_idempotent_at_limit(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Re-adding an existing stock does not fail when the watchlist is full.

    Args:
        app: Isolated Flask application using an in-memory database.
        client: Flask client used to submit the authenticated request.

    Returns:
        None. The assertions verify duplicate handling before the limit check.
    """
    user = create_user(app, "Alice")
    existing_symbols = [f"TST{index}" for index in range(MAX_WATCHLIST_STOCKS)]
    with app.app_context():
        db.session.add_all(
            ManagedSymbol(symbol=symbol, is_active=True)
            for symbol in existing_symbols
        )
        db.session.add_all(
            Watchlist(user_id=user.id, stock_symbol=symbol)
            for symbol in existing_symbols
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.post("/watchlist/TST0/add")

    assert response.status_code == 302
    with app.app_context():
        assert Watchlist.query.filter_by(user_id=user.id).count() == 20


def test_notification_settings_require_authentication(client: FlaskClient) -> None:
    """Redirect anonymous notification-settings requests to login.

    Args:
        client: Flask client used to request the protected settings page.

    Returns:
        None. The assertions verify authentication protection.
    """
    response = client.get("/notifications/stocks/AAPL/new")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_notification_settings_allow_active_stock_outside_watchlist(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Allow price alerts for active stocks outside the user's watchlist.

    Args:
        app: Isolated Flask application used to create the authenticated user.
        client: Flask client used to request the notification-settings page.

    Returns:
        None. The assertion verifies price alerts and watchlists are independent.
    """
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.get("/notifications/stocks/AAPL/new")

    assert response.status_code == 200


def test_notification_settings_render_price_direction_and_channel_fields(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Render persistent price-rule fields for an active stock.

    Args:
        app: Isolated Flask application using an in-memory database.
        client: Flask client used to request the notification-settings page.

    Returns:
        None. The assertions verify read-only identity fields and rule options.
    """
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.get("/notifications/stocks/aapl/new")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'name="symbol" type="text" value="AAPL" readonly' in html
    assert '<option value="price_above">המחיר עולה מעל ל-</option>' in html
    assert '<option value="price_below">המחיר יורד מתחת ל-</option>' in html
    assert 'name="target_price"' in html
    assert 'name="delivery_channel" value="email" checked' in html
    assert "שמירת התראה" in html
    assert "buy_signal" not in html
    assert "wait_signal" not in html


def test_authenticated_stock_page_links_to_notification_settings_without_watchlist(
    app: Flask,
    client: FlaskClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Show the notification button for every authenticated active stock.

    Args:
        app: Isolated Flask application using an in-memory database.
        client: Flask client used to request the watched stock page.
        monkeypatch: Pytest helper used to isolate stock-context construction.

    Returns:
        None. The assertions verify the notification link for a favorite stock.
    """
    create_user(app, "Alice")
    monkeypatch.setattr(
        stock_service,
        "build_stock_context",
        lambda symbol, selected_range: {
            "symbol": symbol,
            "company_name": "Apple Test Company",
            "data_source": "Test data",
            "price": {
                "display": "$100.00",
                "last_updated": None,
                "change_class": "positive",
                "change_display": "+1.00%",
                "volume_display": "1,000",
            },
            "error_message": "Test detail notice",
        },
    )
    login_as(client, "Alice")

    response = client.get("/stocks/AAPL")
    html = response.get_data(as_text=True)

    assert response.status_code == 404
    assert 'href="/notifications/stocks/AAPL/new"' in html
    assert "הגדר התראה" in html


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
