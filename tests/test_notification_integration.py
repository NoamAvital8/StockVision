from __future__ import annotations

from decimal import Decimal

from flask import Flask
from flask.testing import FlaskClient

from website import db
from website.models import ManagedSymbol, StockNotification, Watchlist, utc_now
from website.services import notification_service
from website.services.notification_service import MAX_NOTIFICATIONS_PER_USER
from website.services.symbol_service import deactivate_symbol

from .helpers import create_user, login_as


def _add_watchlist_item(app: Flask, user_id: int, symbol: str) -> None:
    """Persist one watchlist row for a test user.

    :param app: Isolated Flask application that owns the test database.
    :param user_id: Owner of the new watchlist row.
    :param symbol: Stock symbol to add to the watchlist.
    :return: None.
    """
    with app.app_context():
        db.session.add(Watchlist(user_id=user_id, stock_symbol=symbol))
        db.session.commit()


# --- saving a notification -------------------------------------------------

def test_authenticated_user_can_save_a_notification(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A signed-in user can persist a valid notification for a watched stock."""
    user = create_user(app, "Alice")
    _add_watchlist_item(app, user.id, "AAPL")
    login_as(client, "Alice")

    response = client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "150.00",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        notification = StockNotification.query.filter_by(
            user_id=user.id,
            stock_symbol="AAPL",
        ).one()
        assert notification.condition_type == "price_above"
        assert notification.target_price == Decimal("150.00")
        assert notification.triggered_at is None


def test_saved_notification_appears_on_the_page_before_it_triggers(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A just-saved rule is visible immediately, marked as not yet triggered."""
    user = create_user(app, "Alice")
    _add_watchlist_item(app, user.id, "AAPL")
    login_as(client, "Alice")

    client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "150.00",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    response = client.get("/notifications")
    html = response.get_data(as_text=True)

    assert "AAPL" in html
    assert "טרם הופעלה" in html


def test_saving_notification_requires_watchlist_membership(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Saving a notification for a stock outside the watchlist returns 404."""
    create_user(app, "Alice")
    login_as(client, "Alice")

    response = client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "150",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    assert response.status_code == 404


def test_invalid_notification_input_shows_error_and_persists_nothing(
    app: Flask,
    client: FlaskClient,
) -> None:
    """An invalid target price is rejected with a flashed error, not saved."""
    user = create_user(app, "Alice")
    _add_watchlist_item(app, user.id, "AAPL")
    login_as(client, "Alice")

    response = client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "not-a-number",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    assert response.status_code == 302
    with client.session_transaction() as session:
        assert ("error", "מחיר היעד אינו תקין.") in session["_flashes"]
    with app.app_context():
        assert StockNotification.query.filter_by(user_id=user.id).count() == 0


def test_eleventh_notification_is_rejected_with_limit_message(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A user with 10 notifications receives a limit error for an 11th."""
    user = create_user(app, "Alice")
    with app.app_context():
        db.session.add(Watchlist(user_id=user.id, stock_symbol="ZZZZ"))
        db.session.add_all(
            StockNotification(
                user_id=user.id,
                stock_symbol=f"TST{index}",
                target_price=Decimal("10"),
                condition_type="price_above",
                position_status="no_position",
            )
            for index in range(MAX_NOTIFICATIONS_PER_USER)
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.post(
        "/stocks/ZZZZ/notifications/new",
        data={
            "target_price": "10",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    assert response.status_code == 302
    with client.session_transaction() as session:
        assert ("error", "ניתן להגדיר עד 10 התראות בלבד.") in session["_flashes"]
    with app.app_context():
        assert (
            StockNotification.query.filter_by(user_id=user.id).count()
            == MAX_NOTIFICATIONS_PER_USER
        )


def test_duplicate_notification_is_rejected(app: Flask, client: FlaskClient) -> None:
    """Submitting the identical rule twice keeps only one persisted row."""
    user = create_user(app, "Alice")
    _add_watchlist_item(app, user.id, "AAPL")
    login_as(client, "Alice")
    payload = {
        "target_price": "150",
        "condition_type": "price_above",
        "position_status": "no_position",
    }
    client.post("/stocks/AAPL/notifications/new", data=payload)

    response = client.post("/stocks/AAPL/notifications/new", data=payload)

    assert response.status_code == 302
    with app.app_context():
        assert (
            StockNotification.query.filter_by(
                user_id=user.id,
                stock_symbol="AAPL",
            ).count()
            == 1
        )


def test_anonymous_user_cannot_save_notification(client: FlaskClient) -> None:
    """An anonymous save attempt redirects to login instead of persisting."""
    response = client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "150",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


# --- listing and marking notifications read ---------------------------------

def test_notifications_page_lists_pending_and_triggered_for_current_user(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The notifications page shows both statuses, scoped to the current user."""
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
    with app.app_context():
        db.session.add_all(
            [
                StockNotification(
                    user_id=alice.id,
                    stock_symbol="AAPL",
                    target_price=Decimal("100"),
                    condition_type="price_above",
                    position_status="no_position",
                    triggered_at=utc_now(),
                ),
                StockNotification(
                    user_id=alice.id,
                    stock_symbol="MSFT",
                    target_price=Decimal("200"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
                StockNotification(
                    user_id=bob.id,
                    stock_symbol="GOOG",
                    target_price=Decimal("50"),
                    condition_type="price_above",
                    position_status="no_position",
                    triggered_at=utc_now(),
                ),
            ]
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.get("/notifications")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "AAPL" in html
    assert "MSFT" in html
    assert "טרם הופעלה" in html
    assert "GOOG" not in html


def test_user_can_mark_own_notification_read(app: Flask, client: FlaskClient) -> None:
    """A user can mark their own triggered notification as read."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=Decimal("100"),
            condition_type="price_above",
            position_status="no_position",
            triggered_at=utc_now(),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id
    login_as(client, "Alice")

    response = client.post(f"/notifications/{notification_id}/read")

    assert response.status_code == 302
    with app.app_context():
        assert db.session.get(StockNotification, notification_id).read_at is not None


def test_user_cannot_mark_another_users_notification_read(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Marking another user's notification read returns 404 and changes nothing."""
    alice = create_user(app, "Alice")
    create_user(app, "Bob")
    with app.app_context():
        notification = StockNotification(
            user_id=alice.id,
            stock_symbol="AAPL",
            target_price=Decimal("100"),
            condition_type="price_above",
            position_status="no_position",
            triggered_at=utc_now(),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id
    login_as(client, "Bob")

    response = client.post(f"/notifications/{notification_id}/read")

    assert response.status_code == 404
    with app.app_context():
        assert db.session.get(StockNotification, notification_id).read_at is None


def test_user_cannot_list_another_users_notifications_via_api(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The JSON notifications API is scoped strictly to the current user."""
    create_user(app, "Alice")
    bob = create_user(app, "Bob")
    with app.app_context():
        db.session.add(
            StockNotification(
                user_id=bob.id,
                stock_symbol="GOOG",
                target_price=Decimal("50"),
                condition_type="price_above",
                position_status="no_position",
                triggered_at=utc_now(),
            )
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.get("/api/notifications")
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["notifications"] == []
    assert payload["unread_count"] == 0


def test_anonymous_notification_requests_redirect_to_login(
    client: FlaskClient,
) -> None:
    """Anonymous list, read, and API requests all redirect to login."""
    list_response = client.get("/notifications")
    read_response = client.post("/notifications/1/read")
    api_response = client.get("/api/notifications")

    assert list_response.status_code == 302
    assert read_response.status_code == 302
    assert api_response.status_code == 302


# --- cascade deletes ---------------------------------------------------------

def test_removing_watchlist_stock_deletes_its_notifications(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Removing a watchlist stock deletes that user's notifications for it."""
    user = create_user(app, "Alice")
    with app.app_context():
        db.session.add(Watchlist(user_id=user.id, stock_symbol="AAPL"))
        db.session.add(
            StockNotification(
                user_id=user.id,
                stock_symbol="AAPL",
                target_price=Decimal("100"),
                condition_type="price_above",
                position_status="no_position",
            )
        )
        db.session.commit()
    login_as(client, "Alice")

    response = client.post("/watchlist/AAPL/remove")

    assert response.status_code == 302
    with app.app_context():
        assert (
            StockNotification.query.filter_by(
                user_id=user.id,
                stock_symbol="AAPL",
            ).count()
            == 0
        )


def test_removing_watchlist_stock_does_not_affect_another_users_notifications(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Removing one user's watchlist stock leaves another user's rule intact."""
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
    with app.app_context():
        db.session.add_all(
            [
                Watchlist(user_id=alice.id, stock_symbol="AAPL"),
                Watchlist(user_id=bob.id, stock_symbol="AAPL"),
                StockNotification(
                    user_id=alice.id,
                    stock_symbol="AAPL",
                    target_price=Decimal("100"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
                StockNotification(
                    user_id=bob.id,
                    stock_symbol="AAPL",
                    target_price=Decimal("100"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
            ]
        )
        db.session.commit()
    login_as(client, "Alice")

    client.post("/watchlist/AAPL/remove")

    with app.app_context():
        assert StockNotification.query.filter_by(user_id=alice.id).count() == 0
        assert StockNotification.query.filter_by(user_id=bob.id).count() == 1


def test_deactivating_symbol_deletes_watchlists_and_notifications_for_all_users(
    app: Flask,
) -> None:
    """Deactivating a symbol site-wide purges every user's watchlist rows and
    notifications for it, not just one user's."""
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
    with app.app_context():
        db.session.add(ManagedSymbol(symbol="ZZZZ", is_active=True))
        db.session.add_all(
            [
                Watchlist(user_id=alice.id, stock_symbol="ZZZZ"),
                Watchlist(user_id=bob.id, stock_symbol="ZZZZ"),
                StockNotification(
                    user_id=alice.id,
                    stock_symbol="ZZZZ",
                    target_price=Decimal("10"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
                StockNotification(
                    user_id=bob.id,
                    stock_symbol="ZZZZ",
                    target_price=Decimal("20"),
                    condition_type="price_below",
                    position_status="no_position",
                ),
            ]
        )
        db.session.commit()

        changed = deactivate_symbol("ZZZZ")

        assert changed is True
        assert Watchlist.query.filter_by(stock_symbol="ZZZZ").count() == 0
        assert StockNotification.query.filter_by(stock_symbol="ZZZZ").count() == 0
        assert not db.session.get(ManagedSymbol, "ZZZZ").is_active


# --- golden-path smoke test --------------------------------------------------

def test_full_notification_lifecycle_end_to_end(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Save a rule, let the evaluator fire it, then see and read it in-app."""
    user = create_user(app, "Alice")
    _add_watchlist_item(app, user.id, "AAPL")
    login_as(client, "Alice")

    client.post(
        "/stocks/AAPL/notifications/new",
        data={
            "target_price": "150",
            "condition_type": "price_above",
            "position_status": "no_position",
        },
    )

    with app.app_context():
        notification = StockNotification.query.filter_by(
            user_id=user.id,
            stock_symbol="AAPL",
        ).one()
        notification.last_observed_price = Decimal("149")
        db.session.commit()

        notification_service.NotificationEvaluator().on_prices_updated(
            {"AAPL": 151.0}
        )

        assert db.session.get(StockNotification, notification.id).triggered_at is not None
        notification_id = notification.id

    list_response = client.get("/notifications")
    assert "AAPL" in list_response.get_data(as_text=True)

    unread_before = client.get("/api/notifications").get_json()["unread_count"]
    assert unread_before == 1

    client.post(f"/notifications/{notification_id}/read")

    unread_after = client.get("/api/notifications").get_json()["unread_count"]
    assert unread_after == 0
