"""Focused domain tests for persistent price and signal notifications."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from website import db
from website.models import (
    BuySignalSubscription,
    ManagedSymbol,
    NotificationDelivery,
    NotificationEvent,
    PushSubscription,
    StockNotification,
    User,
    Watchlist,
)
from website.services import notification_service as service

from .helpers import create_user


def seed_symbols(app, *symbols: str) -> None:
    with app.app_context():
        for symbol in symbols:
            managed = db.session.get(ManagedSymbol, symbol)
            if managed is None:
                db.session.add(ManagedSymbol(symbol=symbol, is_active=True))
            else:
                managed.is_active = True
        db.session.commit()


def test_rule_is_independent_of_watchlist_and_unique_per_direction(app) -> None:
    user = create_user(app, "RuleOwner")
    seed_symbols(app, "AAPL")

    with app.app_context():
        above = service.create_stock_notification(
            user.id, "aapl", "200", "price_above", "email"
        )
        below = service.create_stock_notification(
            user.id, "AAPL", "150", "price_below", "email"
        )

        assert Watchlist.query.filter_by(user_id=user.id).count() == 0
        assert above.stock_symbol == "AAPL"
        assert above.target_price == Decimal("200.0000")
        assert below.condition_type == "price_below"
        with pytest.raises(service.DuplicateStockNotificationError):
            service.create_stock_notification(
                user.id, "AAPL", "250", "price_above", "email"
            )

        assert StockNotification.query.filter_by(user_id=user.id).count() == 2


def test_database_rejects_same_direction_with_different_target(app) -> None:
    user = create_user(app, "DatabaseUnique")
    seed_symbols(app, "AAPL")
    with app.app_context():
        db.session.add_all(
            [
                StockNotification(
                    user_id=user.id,
                    stock_symbol="AAPL",
                    target_price=200,
                    condition_type="price_above",
                    delivery_channel="email",
                ),
                StockNotification(
                    user_id=user.id,
                    stock_symbol="AAPL",
                    target_price=300,
                    condition_type="price_above",
                    delivery_channel="email",
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_rule_requires_an_active_managed_stock(app) -> None:
    user = create_user(app, "InactiveOwner")
    with app.app_context():
        managed = db.session.get(ManagedSymbol, "AAPL")
        if managed is None:
            db.session.add(ManagedSymbol(symbol="AAPL", is_active=False))
        else:
            managed.is_active = False
        db.session.commit()

        with pytest.raises(service.InactiveStockError):
            service.create_stock_notification(
                user.id, "AAPL", "200", "price_above", "email"
            )


def test_ten_rule_limit_is_enforced_after_duplicate_check(app) -> None:
    user = create_user(app, "LimitOwner")
    symbols = tuple(f"TST{index}" for index in range(6))
    seed_symbols(app, *symbols)

    with app.app_context():
        for symbol in symbols[:5]:
            service.create_stock_notification(
                user.id, symbol, "100", "price_above", "email"
            )
            service.create_stock_notification(
                user.id, symbol, "90", "price_below", "email"
            )

        assert service.active_stock_notification_count(user.id) == 10
        with pytest.raises(service.DuplicateStockNotificationError):
            service.create_stock_notification(
                user.id, symbols[0], "110", "price_above", "email"
            )
        with pytest.raises(service.StockNotificationLimitError):
            service.create_stock_notification(
                user.id, symbols[5], "110", "price_above", "email"
            )
        assert service.active_stock_notification_count(user.id) == 10


def test_web_push_rule_requires_live_owned_subscription(app) -> None:
    user = create_user(app, "PushOwner")
    seed_symbols(app, "AAPL")

    with app.app_context():
        with pytest.raises(service.WebPushUnavailableError):
            service.create_stock_notification(
                user.id, "AAPL", "200", "price_above", "web_push"
            )

        subscription = service.register_push_subscription(
            user.id,
            "https://push.example.test/subscriptions/one",
            "p" * 64,
            "a" * 24,
        )
        rule = service.create_stock_notification(
            user.id, "AAPL", "200", "price_above", "web_push"
        )
        assert rule.delivery_channel == "web_push"
        assert service.user_has_active_push_subscription(user.id)

        service.revoke_push_subscription(user.id, subscription.endpoint)
        assert not service.user_has_active_push_subscription(user.id)


@pytest.mark.parametrize(
    "target",
    [
        "",
        "zero",
        "0",
        "-1",
        "0.00001",
        "NaN",
        "Infinity",
        True,
        "123.456",
        "99.999",
        "100.12345",
    ],
)
def test_invalid_target_prices_are_rejected(app, target) -> None:
    """A price with more than two digits after the decimal point is
    rejected outright, the same as any other invalid price - not silently
    rounded down to two digits, which would quietly set the rule at a
    price the user never actually typed.
    """
    user = create_user(app, f"BadPrice{str(target)[:5]}")
    seed_symbols(app, "AAPL")
    with app.app_context(), pytest.raises(service.NotificationValidationError):
        service.create_stock_notification(
            user.id, "AAPL", target, "price_above", "email"
        )


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("100", Decimal("100.00")),
        ("100.5", Decimal("100.50")),
        ("100.55", Decimal("100.55")),
        ("100.5000", Decimal("100.50")),  # trailing zeros are not "extra" precision
    ],
)
def test_target_price_accepts_up_to_two_decimal_places(app, target, expected) -> None:
    """A price with zero, one, or exactly two significant decimal digits
    is accepted and stored as the value the user asked for.
    """
    user = create_user(app, f"GoodPrice{target.replace('.', '')}")
    seed_symbols(app, "AAPL")
    with app.app_context():
        rule = service.create_stock_notification(
            user.id, "AAPL", target, "price_above", "email"
        )
        assert rule.target_price == expected


def test_price_crossing_creates_one_durable_event_and_consumes_rule(app) -> None:
    user = create_user(app, "CrossOwner")
    seed_symbols(app, "AAPL")
    first = datetime(2026, 8, 19, 14, 0)

    with app.app_context():
        rule = service.create_stock_notification(
            user.id, "AAPL", "100", "price_above", "email"
        )
        rule_id = rule.id
        assert service.evaluate_price_crossings("AAPL", "99", first) == []

        events = service.evaluate_price_crossings(
            "AAPL", "101", first + timedelta(minutes=5)
        )
        assert len(events) == 1
        assert events[0].event_type == service.PRICE_CROSSED_EVENT
        assert events[0].payload["previous_price"] == "99.0000"
        assert events[0].payload["rule_id"] == rule_id
        assert db.session.get(StockNotification, rule_id) is None
        assert StockNotification.query.filter_by(user_id=user.id).count() == 0
        delivery = NotificationDelivery.query.one()
        assert delivery.channel == "email"
        assert delivery.status == "pending"

        assert service.evaluate_price_crossings(
            "AAPL", "102", first + timedelta(minutes=5)
        ) == []
        assert NotificationEvent.query.count() == 1
        assert NotificationDelivery.query.count() == 1


def test_price_crossing_requires_a_real_edge_and_ignores_old_observations(app) -> None:
    user = create_user(app, "EdgeOwner")
    seed_symbols(app, "AAPL")
    first = datetime(2026, 8, 19, 14, 0)

    with app.app_context():
        service.create_stock_notification(
            user.id, "AAPL", "100", "price_below", "email"
        )
        service.evaluate_price_crossings("AAPL", "101", first)
        service.evaluate_price_crossings("AAPL", "99", first - timedelta(minutes=5))
        rule = StockNotification.query.one()
        assert rule.last_observed_price == Decimal("101.0000")

        # Equality is not yet below; the following completed observation is.
        service.evaluate_price_crossings("AAPL", "100", first + timedelta(minutes=5))
        assert StockNotification.query.count() == 1
        service.evaluate_price_crossings("AAPL", "99", first + timedelta(minutes=10))
        assert StockNotification.query.count() == 0
        assert NotificationEvent.query.count() == 1


def test_web_push_event_snapshots_all_active_device_destinations(app) -> None:
    user = create_user(app, "MultiDevice")
    seed_symbols(app, "AAPL")
    first = datetime(2026, 8, 19, 14, 0)

    with app.app_context():
        for suffix in ("phone", "tablet"):
            service.register_push_subscription(
                user.id,
                f"https://push.example.test/{suffix}",
                "p" * 64,
                "a" * 24,
            )
        service.create_stock_notification(
            user.id, "AAPL", "100", "price_above", "web_push"
        )
        service.evaluate_price_crossings("AAPL", "99", first)
        service.evaluate_price_crossings("AAPL", "101", first + timedelta(minutes=5))

        deliveries = NotificationDelivery.query.order_by(
            NotificationDelivery.id
        ).all()
        assert len(deliveries) == 2
        assert {delivery.channel for delivery in deliveries} == {"web_push"}
        assert all(delivery.destination["endpoint"].startswith("https://") for delivery in deliveries)


def test_buy_transition_notifies_only_watchlist_owners_once(app) -> None:
    email_user = create_user(app, "BuyEmail")
    push_user = create_user(app, "BuyPush")
    create_user(app, "NotWatching")
    observed = datetime(2026, 8, 19, 14, 0)

    with app.app_context():
        db.session.add_all(
            [
                Watchlist(user_id=email_user.id, stock_symbol="AAPL"),
                Watchlist(user_id=push_user.id, stock_symbol="AAPL"),
            ]
        )
        db.session.commit()
        service.register_push_subscription(
            push_user.id,
            "https://push.example.test/buy-phone",
            "p" * 64,
            "a" * 24,
        )

        assert service.evaluate_buy_transition("AAPL", False, observed) == []
        events = service.evaluate_buy_transition(
            "AAPL", True, observed + timedelta(minutes=5)
        )
        assert len(events) == 2
        assert {event.user_id for event in events} == {email_user.id, push_user.id}
        assert {delivery.channel for delivery in NotificationDelivery.query.all()} == {
            "email",
            "web_push",
        }

        assert service.evaluate_buy_transition(
            "AAPL", True, observed + timedelta(minutes=10)
        ) == []
        assert NotificationEvent.query.count() == 2


def test_prediction_run_groups_multiple_buy_transitions_per_user(app) -> None:
    grouped_user = create_user(app, "GroupedBuy")
    single_user = create_user(app, "SingleBuy")
    first_observation = datetime(2026, 8, 31, 14, 0)

    with app.app_context():
        db.session.add_all(
            [
                Watchlist(user_id=grouped_user.id, stock_symbol="AAPL"),
                Watchlist(user_id=grouped_user.id, stock_symbol="MSFT"),
                Watchlist(user_id=single_user.id, stock_symbol="AAPL"),
            ]
        )
        db.session.commit()
        initial_predictions = {
            symbol: {
                "close": 100,
                "pairs": {"primary": {"meta_score": 0.4, "cutoff": 0.5}},
            }
            for symbol in ("AAPL", "MSFT")
        }
        buy_predictions = {
            symbol: {
                "close": 101,
                "pairs": {"primary": {"meta_score": 0.6, "cutoff": 0.5}},
            }
            for symbol in ("AAPL", "MSFT")
        }

        assert service.evaluate_prediction_publication(
            initial_predictions,
            first_observation,
        ) == []
        events = service.evaluate_prediction_publication(
            buy_predictions,
            first_observation + timedelta(minutes=5),
        )

        assert len(events) == 2
        grouped_event = next(event for event in events if event.user_id == grouped_user.id)
        single_event = next(event for event in events if event.user_id == single_user.id)
        assert grouped_event.payload["symbol_count"] == 2
        assert grouped_event.payload["symbols"] == ["AAPL", "MSFT"]
        assert grouped_event.stock_symbol is None
        assert grouped_event.target_url == "/watchlist"
        assert "2 מניות" in grouped_event.body
        assert single_event.payload["symbol_count"] == 1
        assert single_event.stock_symbol == "AAPL"
        assert NotificationDelivery.query.count() == 2


def test_follow_all_stocks_groups_every_future_buy_transition(app) -> None:
    follower = create_user(app, "AllBuyFollower")
    first_observation = datetime(2026, 8, 31, 15, 0)

    with app.app_context():
        db.session.add(Watchlist(user_id=follower.id, stock_symbol="AAPL"))
        service.follow_all_buy_signals(follower.id)
        service.register_push_subscription(
            follower.id,
            "https://push.example.test/all-buy-phone",
            "p" * 64,
            "a" * 24,
        )
        assert db.session.get(BuySignalSubscription, follower.id) is not None

        initial_predictions = {
            symbol: {
                "close": 100,
                "pairs": {"primary": {"meta_score": 0.4, "cutoff": 0.5}},
            }
            for symbol in ("AAPL", "MSFT")
        }
        buy_predictions = {
            symbol: {
                "close": 101,
                "pairs": {"primary": {"meta_score": 0.6, "cutoff": 0.5}},
            }
            for symbol in ("AAPL", "MSFT")
        }

        assert service.evaluate_prediction_publication(
            initial_predictions,
            first_observation,
        ) == []
        events = service.evaluate_prediction_publication(
            buy_predictions,
            first_observation + timedelta(minutes=5),
        )

        assert len(events) == 1
        event = events[0]
        assert event.user_id == follower.id
        assert event.payload["symbol_count"] == 2
        assert event.payload["symbols"] == ["AAPL", "MSFT"]
        assert event.payload["scope"] == "all_stocks"
        assert event.target_url == "/stocks"
        assert NotificationDelivery.query.count() == 1
        assert NotificationDelivery.query.one().channel == "web_push"


def test_unfollow_all_stocks_keeps_watchlist_buy_notifications(app) -> None:
    follower = create_user(app, "UnfollowAllBuy")
    observed = datetime(2026, 8, 31, 16, 0)

    with app.app_context():
        db.session.add(Watchlist(user_id=follower.id, stock_symbol="AAPL"))
        service.follow_all_buy_signals(follower.id)
        service.unfollow_all_buy_signals(follower.id)

        assert not service.user_follows_all_buy_signals(follower.id)
        events = service.queue_grouped_buy_signal_events(
            ("AAPL", "MSFT"),
            observed,
            operation_key="after-unfollow",
        )

        assert len(events) == 1
        assert events[0].payload["symbols"] == ["AAPL"]
        assert events[0].payload["scope"] == "watchlist"


def test_stock_removal_queues_one_event_per_owner_and_deletes_only_that_symbol(app) -> None:
    first = create_user(app, "RemovedFirst")
    second = create_user(app, "RemovedSecond")
    seed_symbols(app, "AAPL", "MSFT")
    removed_at = datetime(2026, 8, 19, 14, 0)

    with app.app_context():
        service.create_stock_notification(
            first.id, "AAPL", "100", "price_above", "email"
        )
        service.create_stock_notification(
            first.id, "AAPL", "80", "price_below", "email"
        )
        service.create_stock_notification(
            second.id, "AAPL", "90", "price_below", "email"
        )
        service.create_stock_notification(
            second.id, "MSFT", "500", "price_above", "email"
        )

        events = service.queue_stock_removed_events_and_delete_rules(
            "AAPL",
            operation_key="admin-removal-1",
            removed_at=removed_at,
        )
        assert len(events) == 2
        assert {event.user_id for event in events} == {first.id, second.id}
        assert {event.payload["deleted_rule_count"] for event in events} == {1, 2}
        assert StockNotification.query.filter_by(stock_symbol="AAPL").count() == 0
        assert StockNotification.query.filter_by(stock_symbol="MSFT").count() == 1
        assert NotificationDelivery.query.count() == 2


def test_generic_event_entry_point_is_idempotent_for_forum_use(app) -> None:
    user = create_user(app, "ForumRecipient")
    with app.app_context():
        first = service.queue_notification_event(
            user_id=user.id,
            event_type=service.FORUM_COMMENT_REPLY_EVENT,
            idempotency_key="forum-comment-123-recipient-1",
            title="תגובה חדשה",
            body="מישהו הגיב לתגובה שלך.",
            target_url="/forum/posts/12#comment-123",
            channels=("email",),
            source_type="forum_comment",
            source_id="123",
        )
        second = service.queue_notification_event(
            user_id=user.id,
            event_type=service.FORUM_COMMENT_REPLY_EVENT,
            idempotency_key="forum-comment-123-recipient-1",
            title="תגובה חדשה",
            body="מישהו הגיב לתגובה שלך.",
            target_url="/forum/posts/12#comment-123",
            channels=("email",),
        )
        assert first.id == second.id
        assert NotificationEvent.query.count() == 1
        assert NotificationDelivery.query.count() == 1


def test_push_endpoint_rebinding_prevents_cross_account_delivery(app) -> None:
    first = create_user(app, "SharedDeviceOne")
    second = create_user(app, "SharedDeviceTwo")
    endpoint = "https://push.example.test/shared-device"
    with app.app_context():
        service.register_push_subscription(first.id, endpoint, "p" * 64, "a" * 24)
        service.register_push_subscription(second.id, endpoint, "q" * 64, "b" * 24)
        subscription = PushSubscription.query.one()
        assert subscription.user_id == second.id
        assert subscription.p256dh == "q" * 64
