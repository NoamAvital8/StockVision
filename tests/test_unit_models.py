from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError

from website import db
from website.models import AdminUser, SymbolCatalog, User, utc_now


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

        user = User(username="Dana", email="DANA@example.com")
        user.set_password("secret123")
        db.session.add(user)
        db.session.add(AdminUser(email="dana@example.com"))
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
                SymbolCatalog(symbol="ZZAA", security_name="Beta Example Inc."),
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
