import os
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from . import db


PRIMARY_ADMIN_EMAIL = os.environ.get(
    "PRIMARY_ADMIN_EMAIL",
    "admin@example.com",
).strip().lower()


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(
        db.String(30),
        unique=True,
        nullable=False,
        index=True,
    )
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    watchlist_items = db.relationship(
        "Watchlist",
        backref="user",
        cascade="all, delete-orphan",
        lazy=True,
    )
    symbol_requests = db.relationship(
        "SymbolRequest",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy=True,
    )
    bug_reports = db.relationship(
        "BugReport",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy=True,
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self):
        return AdminUser.query.filter_by(email=self.email.lower()).first() is not None


class Watchlist(db.Model):
    __table_args__ = (
        db.UniqueConstraint("user_id", "stock_symbol", name="uq_watchlist_user_symbol"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    stock_symbol = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


class AdminUser(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    added_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    added_by = db.relationship("User", foreign_keys=[added_by_user_id])


class ManagedSymbol(db.Model):
    symbol = db.Column(db.String(16), primary_key=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    added_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    added_by = db.relationship("User", foreign_keys=[added_by_user_id])


class SymbolCatalog(db.Model):
    symbol = db.Column(db.String(16), primary_key=True)
    security_name = db.Column(db.String(255), nullable=False)
    exchange = db.Column(db.String(32), nullable=True)
    is_us_listed = db.Column(db.Boolean, default=True, nullable=False, index=True)
    is_test_issue = db.Column(db.Boolean, default=False, nullable=False)
    verification_source = db.Column(db.String(64), nullable=True)
    last_verified_at = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    __table_args__ = (
        db.Index(
            "uq_symbol_catalog_symbol_lower",
            db.func.lower(symbol),
            unique=True,
        ),
        db.Index(
            "uq_symbol_catalog_security_name_lower",
            db.func.lower(security_name),
            unique=True,
        ),
    )


class SymbolRequest(db.Model):
    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "symbol",
            name="uq_symbol_request_user_symbol",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    symbol = db.Column(db.String(16), nullable=False, index=True)
    company_name = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", back_populates="symbol_requests")


class BugReport(db.Model):
    __table_args__ = (
        db.UniqueConstraint(
            "idempotency_key",
            name="uq_bug_report_idempotency_key",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    idempotency_key = db.Column(db.String(64), nullable=False)
    description = db.Column(db.Text, nullable=False)
    page_url = db.Column(db.String(2048), nullable=False, default="")
    user_agent = db.Column(db.String(512), nullable=False, default="")
    delivery_status = db.Column(db.String(32), nullable=False, default="pending")
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    delivered_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship("User", back_populates="bug_reports")
