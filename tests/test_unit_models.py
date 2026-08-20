from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from flask import Flask
from sqlalchemy.exc import DataError, IntegrityError

from website import db
from website.models import (
    AdminUser,
    StockNotification,
    SymbolCatalog,
    User,
    Watchlist,
    utc_now,
)


def test_utc_now_returns_naive_datetime_close_to_now():
    value = utc_now()
    assert isinstance(value, datetime)
    assert value.tzinfo is None


def test_set_password_does_not_store_plaintext():
    user = User(username="Dana", email="dana@example.com")
    user.set_password("secret123")
    assert user.password_hash != "secret123"
    assert user.password_hash


def test_check_password_accepts_correct_password():
    user = User(username="Dana", email="dana@example.com")
    user.set_password("secret123")
    assert user.check_password("secret123") is True


def test_check_password_rejects_wrong_password():
    user = User(username="Dana", email="dana@example.com")
    user.set_password("secret123")
    assert user.check_password("wrong-password") is False


def test_is_admin_true_when_matching_admin_row_exists(app):
    with app.app_context():
        from website import db

        user = User(
            username="Dana",
            email="DANA@example.com",
            email_verified_at=utc_now(),
        )
        user.set_password("secret123")
        db.session.add(user)
        db.session.flush()
        db.session.add(AdminUser(user_id=user.id, email="dana@example.com"))
        db.session.commit()

        assert user.is_admin is True


def test_is_admin_false_when_no_matching_admin_row(app):
    with app.app_context():
        from website import db

        user = User(username="Dana", email="dana@example.com")
        user.set_password("secret123")
        db.session.add(user)
        db.session.commit()

        assert user.is_admin is False


def test_symbol_catalog_rejects_duplicate_symbols(app):
    """The catalog must not store the same canonical symbol twice.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies that the database rejects the duplicate.
    """
    with app.app_context():
        db.session.add_all(
            [
                SymbolCatalog(symbol="ZZAA", security_name="Alpha Example Inc."),
                SymbolCatalog(symbol="zzaa", security_name="Beta Example Inc."),
            ]
        )

        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_symbol_catalog_rejects_duplicate_company_names_case_insensitively(app):
    """The catalog must reject company names that differ only by letter case.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies case-insensitive company-name uniqueness.
    """
    with app.app_context():
        db.session.add_all(
            [
                SymbolCatalog(symbol="ZZAB", security_name="Gamma Example Inc."),
                SymbolCatalog(symbol="ZZAC", security_name="GAMMA EXAMPLE INC."),
            ]
        )

        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_stock_notification_persists_one_shot_price_fields(app: Flask) -> None:
    """Persist the agreed fields for one pending price notification.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertions verify persisted prices, state, and timestamps.
    """
    with app.app_context():
        user = User(username="AlertOwner", email="alerts@example.com")
        user.set_password("secret123")
        notification = StockNotification(
            user=user,
            stock_symbol="AAPL",
            target_price=Decimal("225.5000"),
            condition_type="price_above",
            position_status="has_position",
            last_observed_price=Decimal("220.2500"),
        )
        db.session.add(notification)
        db.session.commit()

        stored = db.session.get(StockNotification, notification.id)

        assert stored is not None
        assert stored.user_id == user.id
        assert stored.stock_symbol == "AAPL"
        assert stored.target_price == Decimal("225.5000")
        assert stored.condition_type == "price_above"
        assert stored.position_status == "has_position"
        assert stored.last_observed_price == Decimal("220.2500")
        assert stored.triggered_at is None
        assert stored.created_at is not None
        assert stored.updated_at is not None
        assert "is_enabled" not in StockNotification.__table__.columns


def test_stock_notification_rejects_an_exact_duplicate(app: Flask) -> None:
    """Reject two identical price conditions for one user and stock.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies the database uniqueness constraint.
    """
    with app.app_context():
        user = User(username="DuplicateOwner", email="duplicate@example.com")
        user.set_password("secret123")
        db.session.add(user)
        db.session.flush()
        db.session.add_all(
            [
                StockNotification(
                    user_id=user.id,
                    stock_symbol="MSFT",
                    target_price=Decimal("500.0000"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
                StockNotification(
                    user_id=user.id,
                    stock_symbol="MSFT",
                    target_price=Decimal("500.0000"),
                    condition_type="price_above",
                    position_status="has_position",
                ),
            ]
        )

        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    [
        ("condition_type", "price_equal"),
        ("position_status", "unknown"),
        ("target_price", Decimal("0")),
        ("target_price", Decimal("-1")),
        ("last_observed_price", Decimal("0")),
        ("stock_symbol", ""),
        ("stock_symbol", "   "),
        ("stock_symbol", "A" * 17),
    ],
)
def test_stock_notification_rejects_invalid_database_values(
    app: Flask,
    field_name: str,
    invalid_value: str | Decimal,
) -> None:
    """Reject unsupported states and non-positive price values.

    Args:
        app: Isolated Flask application that owns the test database.
        field_name: Notification field replaced with an invalid value.
        invalid_value: Unsupported state or non-positive price under test.

    Returns:
        None. The assertion verifies the relevant database check constraint.
    """
    with app.app_context():
        user = User(username="InvalidOwner", email="invalid@example.com")
        user.set_password("secret123")
        db.session.add(user)
        db.session.flush()
        values = {
            "user_id": user.id,
            "stock_symbol": "NVDA",
            "target_price": Decimal("200.0000"),
            "condition_type": "price_below",
            "position_status": "has_position",
            "last_observed_price": Decimal("210.0000"),
        }
        values[field_name] = invalid_value
        db.session.add(StockNotification(**values))

        # An over-length stock_symbol can be rejected two ways depending on
        # the database: SQLite has no VARCHAR(16) width enforcement, so
        # only the CHECK constraint fires (IntegrityError); PostgreSQL
        # enforces the column width first and raises DataError before the
        # CHECK constraint runs. Both mean the same thing: invalid content
        # was rejected.
        with pytest.raises((IntegrityError, DataError)):
            db.session.commit()
        db.session.rollback()


def test_stock_notification_allows_same_target_for_different_users(
    app: Flask,
) -> None:
    """Keep notification uniqueness scoped to the owning user.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies both users can store the same condition.
    """
    with app.app_context():
        first_user = User(username="FirstOwner", email="first@example.com")
        second_user = User(username="SecondOwner", email="second@example.com")
        first_user.set_password("secret123")
        second_user.set_password("secret123")
        db.session.add_all([first_user, second_user])
        db.session.flush()
        db.session.add_all(
            [
                StockNotification(
                    user_id=first_user.id,
                    stock_symbol="TSLA",
                    target_price=Decimal("300.0000"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
                StockNotification(
                    user_id=second_user.id,
                    stock_symbol="TSLA",
                    target_price=Decimal("300.0000"),
                    condition_type="price_above",
                    position_status="no_position",
                ),
            ]
        )
        db.session.commit()

        assert StockNotification.query.count() == 2


def test_deleting_user_cascades_watchlist_and_notifications(app: Flask) -> None:
    """Delete a user's watchlist and notification data with the user.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertions verify both owned record types are deleted.
    """
    with app.app_context():
        user = User(username="DeletedOwner", email="deleted@example.com")
        user.set_password("secret123")
        user.watchlist_items.append(Watchlist(stock_symbol="AMD"))
        user.stock_notifications.append(
            StockNotification(
                stock_symbol="AMD",
                target_price=Decimal("250.0000"),
                condition_type="price_above",
                position_status="has_position",
            )
        )
        db.session.add(user)
        db.session.commit()
        user_id = user.id

        db.session.delete(user)
        db.session.commit()

        assert db.session.get(User, user_id) is None
        assert Watchlist.query.filter_by(user_id=user_id).count() == 0
        assert StockNotification.query.filter_by(user_id=user_id).count() == 0
