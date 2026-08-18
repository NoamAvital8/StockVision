from __future__ import annotations

from decimal import Decimal

import pytest
from flask import Flask

from website import db
from website.models import StockNotification, utc_now
from website.services import notification_service as svc

from .helpers import create_user


# --- create_stock_notification validation --------------------------------

def test_create_stock_notification_persists_valid_rule(app: Flask) -> None:
    """A well-formed rule is persisted with the submitted fields."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = svc.create_stock_notification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price="150.50",
            condition_type="price_above",
            position_status="no_position",
        )

        assert notification.id is not None
        assert notification.target_price == Decimal("150.50")
        assert notification.triggered_at is None
        assert notification.read_at is None


@pytest.mark.parametrize(
    ("target_price", "condition_type", "position_status", "expected_code"),
    [
        ("0", "price_above", "no_position", "invalid_target_price"),
        ("-5", "price_above", "no_position", "invalid_target_price"),
        ("not-a-number", "price_above", "no_position", "invalid_target_price"),
        ("100", "sideways", "no_position", "invalid_condition_type"),
        ("100", "price_above", "unsure", "invalid_position_status"),
    ],
)
def test_create_stock_notification_rejects_invalid_input(
    app: Flask,
    target_price: str,
    condition_type: str,
    position_status: str,
    expected_code: str,
) -> None:
    """Each invalid field maps to its own stable validation error code."""
    user = create_user(app, "Alice")
    with app.app_context(), pytest.raises(svc.NotificationValidationError) as error:
        svc.create_stock_notification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=target_price,
            condition_type=condition_type,
            position_status=position_status,
        )

    assert error.value.code == expected_code


def test_create_stock_notification_rejects_exact_duplicate(app: Flask) -> None:
    """A second identical rule for the same user is rejected, not duplicated."""
    user = create_user(app, "Alice")
    with app.app_context():
        svc.create_stock_notification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price="100",
            condition_type="price_above",
            position_status="no_position",
        )

        with pytest.raises(svc.NotificationValidationError) as error:
            svc.create_stock_notification(
                user_id=user.id,
                stock_symbol="AAPL",
                target_price="100",
                condition_type="price_above",
                position_status="no_position",
            )

        assert error.value.code == "duplicate_notification"
        assert StockNotification.query.filter_by(user_id=user.id).count() == 1


def test_create_stock_notification_enforces_ten_notification_cap(app: Flask) -> None:
    """An 11th notification for the same user is rejected."""
    user = create_user(app, "Alice")
    with app.app_context():
        for index in range(svc.MAX_NOTIFICATIONS_PER_USER):
            svc.create_stock_notification(
                user_id=user.id,
                stock_symbol=f"TST{index}",
                target_price="10",
                condition_type="price_above",
                position_status="no_position",
            )

        with pytest.raises(svc.NotificationValidationError) as error:
            svc.create_stock_notification(
                user_id=user.id,
                stock_symbol="TST99",
                target_price="10",
                condition_type="price_above",
                position_status="no_position",
            )

        assert error.value.code == "notification_limit_reached"
        assert (
            StockNotification.query.filter_by(user_id=user.id).count()
            == svc.MAX_NOTIFICATIONS_PER_USER
        )


# --- list_notifications_for_user / count_unread_notifications ------------

def test_list_notifications_for_user_includes_pending_but_not_other_users(
    app: Flask,
) -> None:
    """Both pending and triggered rows return, scoped to the current user."""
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

        results = svc.list_notifications_for_user(alice.id)

        assert {item.stock_symbol for item in results} == {"AAPL", "MSFT"}
        assert svc.count_unread_notifications(alice.id) == 1


def test_mark_notification_read_rejects_other_users_notification(app: Flask) -> None:
    """A user can never mark another user's notification as read."""
    alice = create_user(app, "Alice")
    bob = create_user(app, "Bob")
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

        marked = svc.mark_notification_read(bob.id, notification_id)

        assert marked is False
        assert db.session.get(StockNotification, notification_id).read_at is None


def test_format_notification_message_includes_symbol_and_price() -> None:
    """The generated message names the symbol and the configured target price."""
    notification = StockNotification(
        stock_symbol="AAPL",
        target_price=Decimal("150.00"),
        condition_type="price_above",
        position_status="no_position",
    )

    message = svc.format_notification_message(notification)

    assert "AAPL" in message
    assert "150.00" in message


# --- NotificationEvaluator --------------------------------------------------

def test_evaluator_triggers_on_upward_price_crossing(app: Flask) -> None:
    """A price_above rule fires when the new price crosses up through target."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=Decimal("150"),
            condition_type="price_above",
            position_status="no_position",
            last_observed_price=Decimal("149"),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id

        svc.NotificationEvaluator().on_prices_updated({"AAPL": 151.0})

        updated = db.session.get(StockNotification, notification_id)
        assert updated.triggered_at is not None
        assert float(updated.last_observed_price) == 151.0


def test_evaluator_triggers_on_downward_price_crossing(app: Flask) -> None:
    """A price_below rule fires when the new price crosses down through target."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=Decimal("150"),
            condition_type="price_below",
            position_status="no_position",
            last_observed_price=Decimal("151"),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id

        svc.NotificationEvaluator().on_prices_updated({"AAPL": 149.0})

        assert db.session.get(StockNotification, notification_id).triggered_at is not None


def test_evaluator_first_observation_only_records_a_baseline(app: Flask) -> None:
    """A brand-new rule does not fire immediately even if already past target."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=Decimal("100"),
            condition_type="price_above",
            position_status="no_position",
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id

        svc.NotificationEvaluator().on_prices_updated({"AAPL": 200.0})

        updated = db.session.get(StockNotification, notification_id)
        assert updated.triggered_at is None
        assert float(updated.last_observed_price) == 200.0


def test_evaluator_never_triggers_a_rule_twice(app: Flask) -> None:
    """A one-shot rule stays fired and is excluded from later evaluations."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="AAPL",
            target_price=Decimal("150"),
            condition_type="price_above",
            position_status="no_position",
            last_observed_price=Decimal("149"),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id

        evaluator = svc.NotificationEvaluator()
        evaluator.on_prices_updated({"AAPL": 151.0})
        first_trigger = db.session.get(StockNotification, notification_id).triggered_at
        assert first_trigger is not None

        evaluator.on_prices_updated({"AAPL": 160.0})

        updated = db.session.get(StockNotification, notification_id)
        assert updated.triggered_at == first_trigger
        assert float(updated.last_observed_price) == 151.0


def test_evaluator_ignores_symbols_outside_the_update(app: Flask) -> None:
    """Only symbols present in the price update are queried and evaluated."""
    user = create_user(app, "Alice")
    with app.app_context():
        notification = StockNotification(
            user_id=user.id,
            stock_symbol="MSFT",
            target_price=Decimal("100"),
            condition_type="price_above",
            position_status="no_position",
            last_observed_price=Decimal("99"),
        )
        db.session.add(notification)
        db.session.commit()
        notification_id = notification.id

        svc.NotificationEvaluator().on_prices_updated({"AAPL": 500.0})

        updated = db.session.get(StockNotification, notification_id)
        assert updated.triggered_at is None
        assert float(updated.last_observed_price) == 99.0


def test_evaluator_does_nothing_for_an_empty_price_update() -> None:
    """An empty price mapping is a no-op and never touches the database."""
    svc.NotificationEvaluator().on_prices_updated({})
