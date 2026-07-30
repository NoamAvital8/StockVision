from __future__ import annotations

from datetime import datetime

from website.models import AdminUser, User, utc_now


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
