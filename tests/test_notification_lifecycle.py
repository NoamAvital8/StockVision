"""Cross-feature lifecycle tests for rules, symbols, workers, and migrations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from website import create_app, db
from website.models import (
    ManagedSymbol,
    NotificationDelivery,
    NotificationEvent,
    StockNotification,
    StockSignalState,
    Watchlist,
)
from website.services import database_service, notification_service, symbol_service

from .helpers import create_user


def _activate(symbol: str = "AAPL") -> None:
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None:
        db.session.add(ManagedSymbol(symbol=symbol, is_active=True))
    else:
        managed.is_active = True
    db.session.commit()


def test_symbol_deactivation_deletes_rules_and_queues_one_event_per_owner(app) -> None:
    """Site removal is atomic and falls back to email for a revoked phone."""

    first = create_user(app, "RemovalFirst")
    second = create_user(app, "RemovalSecond")
    with app.app_context():
        _activate()
        notification_service.create_stock_notification(
            first.id, "AAPL", "210", "price_above", "email"
        )
        notification_service.create_stock_notification(
            first.id, "AAPL", "160", "price_below", "email"
        )
        subscription = notification_service.register_push_subscription(
            second.id,
            "https://push.example.test/removal-phone",
            "p" * 64,
            "a" * 24,
        )
        notification_service.create_stock_notification(
            second.id, "AAPL", "220", "price_above", "web_push"
        )
        notification_service.revoke_push_subscription(second.id, subscription.endpoint)
        db.session.add_all(
            [
                Watchlist(user_id=first.id, stock_symbol="AAPL"),
                Watchlist(user_id=second.id, stock_symbol="AAPL"),
                StockSignalState(
                    symbol="AAPL",
                    is_buy=True,
                    observed_at=datetime(2026, 8, 20, 8, 0),
                ),
            ]
        )
        db.session.commit()

        assert symbol_service.deactivate_symbol("AAPL") is True

        assert db.session.get(ManagedSymbol, "AAPL").is_active is False
        assert StockNotification.query.filter_by(stock_symbol="AAPL").count() == 0
        assert Watchlist.query.filter_by(stock_symbol="AAPL").count() == 0
        assert db.session.get(StockSignalState, "AAPL") is None
        events = NotificationEvent.query.filter_by(
            event_type=notification_service.STOCK_REMOVED_EVENT
        ).all()
        assert {event.user_id for event in events} == {first.id, second.id}
        assert {event.user_id: event.payload["deleted_rule_count"] for event in events} == {
            first.id: 2,
            second.id: 1,
        }
        deliveries = NotificationDelivery.query.filter(
            NotificationDelivery.event_id.in_([event.id for event in events])
        ).all()
        assert len(deliveries) == 2
        assert {delivery.channel for delivery in deliveries} == {"email"}


def test_symbol_deactivation_rolls_back_when_notification_queue_fails(
    app,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queue failure cannot leave a stock inactive with orphaned rules."""

    owner = create_user(app, "RemovalRollback")
    with app.app_context():
        _activate()
        notification_service.create_stock_notification(
            owner.id, "AAPL", "200", "price_above", "email"
        )
        db.session.add(Watchlist(user_id=owner.id, stock_symbol="AAPL"))
        db.session.commit()

        def fail_queue(*args, **kwargs):
            del args, kwargs
            raise RuntimeError("outbox unavailable")

        monkeypatch.setattr(
            notification_service,
            "queue_stock_removed_events_and_delete_rules",
            fail_queue,
        )
        with pytest.raises(RuntimeError, match="outbox unavailable"):
            symbol_service.deactivate_symbol("AAPL")

        assert db.session.get(ManagedSymbol, "AAPL").is_active is True
        assert StockNotification.query.filter_by(stock_symbol="AAPL").count() == 1
        assert Watchlist.query.filter_by(stock_symbol="AAPL").count() == 1


def test_prediction_publication_drives_price_and_watchlist_buy_events(app) -> None:
    """One completed worker publication evaluates both notification sources."""

    rule_owner = create_user(app, "PublicationRule")
    watcher = create_user(app, "PublicationWatcher")
    first_observation = datetime(2026, 8, 20, 8, 0, tzinfo=timezone.utc)
    with app.app_context():
        _activate()
        notification_service.create_stock_notification(
            rule_owner.id, "AAPL", "100", "price_above", "email"
        )
        db.session.add(Watchlist(user_id=watcher.id, stock_symbol="AAPL"))
        db.session.commit()

        initial = notification_service.evaluate_prediction_publication(
            {
                "AAPL": {
                    "close": 90,
                    "pairs": {
                        "primary": {
                            "meta_score": 0.4,
                            "cutoff": 0.5,
                            "buy": True,
                        }
                    },
                }
            },
            first_observation,
        )
        triggered = notification_service.evaluate_prediction_publication(
            {
                "AAPL": {
                    "close": 110,
                    "pairs": {
                        "primary": {
                            "meta_score": 0.6,
                            "cutoff": 0.5,
                            "buy": False,
                        }
                    },
                }
            },
            first_observation + timedelta(minutes=5),
        )

        assert initial == []
        assert {event.event_type for event in triggered} == {
            notification_service.PRICE_CROSSED_EVENT,
            notification_service.BUY_SIGNAL_EVENT,
        }
        assert {event.user_id for event in triggered} == {rule_owner.id, watcher.id}
        assert StockNotification.query.filter_by(user_id=rule_owner.id).count() == 0


def test_legacy_sqlite_notification_schema_is_rebuilt_without_duplicates() -> None:
    """An old four-column unique rule table upgrades while retaining newest data.
    This exercises _rebuild_sqlite_stock_notification_table(), which only
    runs for the sqlite dialect (PostgreSQL takes a separate ALTER/DROP
    CONSTRAINT path in ensure_notification_schema()), and the raw legacy
    DDL below (INTEGER PRIMARY KEY, DATETIME columns) is SQLite syntax. So
    this always builds its own SQLite app instead of using the shared app
    fixture, which in CI may point at a real PostgreSQL service container.
    """
    app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    owner = create_user(app, "MigrationOwner")
    with app.app_context():
        db.session.execute(text("DROP TABLE stock_notification"))
        db.session.execute(
            text(
                """
                CREATE TABLE stock_notification (
                    id INTEGER NOT NULL PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    stock_symbol VARCHAR(16) NOT NULL,
                    target_price NUMERIC(18, 4) NOT NULL,
                    condition_type VARCHAR(16) NOT NULL,
                    position_status VARCHAR(16) NOT NULL,
                    last_observed_price NUMERIC(18, 4),
                    triggered_at DATETIME,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL,
                    CONSTRAINT uq_legacy_rule UNIQUE (
                        user_id, stock_symbol, condition_type, target_price
                    ),
                    FOREIGN KEY(user_id) REFERENCES user(id)
                )
                """
            )
        )
        db.session.execute(
            text(
                """
                INSERT INTO stock_notification (
                    id, user_id, stock_symbol, target_price, condition_type,
                    position_status, last_observed_price, triggered_at,
                    created_at, updated_at
                ) VALUES
                    (1, :user_id, 'AAPL', 100, 'price_above', 'no_position',
                     90, NULL, '2026-08-19 08:00:00', '2026-08-19 08:00:00'),
                    (2, :user_id, 'AAPL', 120, 'price_above', 'no_position',
                     95, NULL, '2026-08-20 08:00:00', '2026-08-20 08:00:00')
                """
            ),
            {"user_id": owner.id},
        )
        db.session.commit()

        database_service.ensure_notification_schema()

        schema = inspect(db.engine)
        columns = {column["name"] for column in schema.get_columns("stock_notification")}
        constraints = {
            frozenset(constraint.get("column_names") or ())
            for constraint in schema.get_unique_constraints("stock_notification")
        }
        assert {"delivery_channel", "last_observed_at"}.issubset(columns)
        assert frozenset({"user_id", "stock_symbol", "condition_type"}) in constraints
        retained = StockNotification.query.one()
        assert retained.id == 2
        assert str(retained.target_price) == "120.0000"
        assert retained.delivery_channel == "email"

        db.session.add(
            StockNotification(
                user_id=owner.id,
                stock_symbol="AAPL",
                target_price=130,
                condition_type="price_above",
                delivery_channel="email",
            )
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
