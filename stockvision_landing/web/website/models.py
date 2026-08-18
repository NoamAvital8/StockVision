from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from . import db


def utc_now() -> datetime:
    """Return a timezone-naive UTC timestamp for database columns.

    Args:
        None.

    Returns:
        The current UTC date and time without attached timezone information.
    """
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
    email_verified_at = db.Column(db.DateTime, nullable=True)
    session_version = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    watchlist_items = db.relationship(
        "Watchlist",
        backref="user",
        cascade="all, delete-orphan",
        lazy=True,
    )
    stock_notifications = db.relationship(
        "StockNotification",
        back_populates="user",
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
    account_tokens = db.relationship(
        "AccountToken",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy=True,
    )
    account_email_throttles = db.relationship(
        "AccountEmailThrottle",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy=True,
    )

    def set_password(self, password: str) -> None:
        """Hash and store a password that was validated by the service layer.

        Args:
            password: Plain-text password accepted by account validation.

        Returns:
            None. The generated password hash is stored on this user.
        """
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        """Return whether a candidate password matches the stored hash.

        Args:
            password: Plain-text password supplied during authentication.

        Returns:
            True when the candidate matches the stored password hash.
        """
        return check_password_hash(self.password_hash, password)

    @property
    def is_admin(self) -> bool:
        """Return whether this verified user has administrator access.

        Args:
            None.

        Returns:
            True when an administrator record is bound to this verified user.
        """
        return bool(
            self.email_verified_at is not None
            and AdminUser.query.filter_by(user_id=self.id).first() is not None
        )


class AccountToken(db.Model):
    """Store a hashed, expiring, one-use account action token."""

    __table_args__ = (
        db.CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')",
            name="ck_account_token_purpose",
        ),
        db.Index(
            "ix_account_token_user_purpose_used",
            "user_id",
            "purpose",
            "used_at",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    purpose = db.Column(db.String(32), nullable=False)
    token_digest = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email_snapshot = db.Column(db.String(255), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False, index=True)
    used_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", back_populates="account_tokens")


class AccountEmailThrottle(db.Model):
    """Serialize the five-minute email cooldown per user and purpose."""

    __table_args__ = (
        db.CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')",
            name="ck_account_email_throttle_purpose",
        ),
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True,
    )
    purpose = db.Column(db.String(32), primary_key=True)
    next_allowed_at = db.Column(db.DateTime, nullable=False, index=True)

    user = db.relationship("User", back_populates="account_email_throttles")


class Watchlist(db.Model):
    __table_args__ = (
        db.UniqueConstraint("user_id", "stock_symbol", name="uq_watchlist_user_symbol"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    stock_symbol = db.Column(db.String(16), nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


class StockNotification(db.Model):
    """Store one user's one-shot notification for a stock-price crossing.

    The record stores an absolute target price and whether that price must be
    crossed upward or downward. ``last_observed_price`` supports transition
    detection, while a non-null ``triggered_at`` permanently marks the one-shot
    notification as completed. Once triggered, the same row doubles as the
    in-app notification: a non-null ``read_at`` marks that the user has seen it
    on the notifications page. There is no re-arm field; a triggered rule must
    be recreated to be notified again.
    """

    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "stock_symbol",
            "condition_type",
            "target_price",
            name="uq_stock_notification_user_symbol_condition_price",
        ),
        db.CheckConstraint(
            "condition_type IN ('price_above', 'price_below')",
            name="ck_stock_notification_condition_type",
        ),
        db.CheckConstraint(
            "position_status IN ('no_position', 'has_position')",
            name="ck_stock_notification_position_status",
        ),
        db.CheckConstraint(
            "target_price > 0",
            name="ck_stock_notification_target_price_positive",
        ),
        db.CheckConstraint(
            "last_observed_price IS NULL OR last_observed_price > 0",
            name="ck_stock_notification_last_price_positive",
        ),
        db.CheckConstraint(
            "length(trim(stock_symbol)) BETWEEN 1 AND 16",
            name="ck_stock_notification_symbol_length",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=False,
        index=True,
    )
    stock_symbol = db.Column(db.String(16), nullable=False, index=True)
    target_price = db.Column(db.Numeric(18, 4), nullable=False)
    condition_type = db.Column(db.String(16), nullable=False)
    position_status = db.Column(db.String(16), nullable=False)
    last_observed_price = db.Column(db.Numeric(18, 4), nullable=True)
    triggered_at = db.Column(db.DateTime, nullable=True)
    read_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user = db.relationship("User", back_populates="stock_notifications")


class AdminUser(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    email = db.Column(
        db.String(255),
        unique=True,
        nullable=False,
        index=True,
    )
    added_by_user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", foreign_keys=[user_id])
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
