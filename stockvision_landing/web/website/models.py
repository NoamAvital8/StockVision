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
    push_subscriptions = db.relationship(
        "PushSubscription",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy=True,
    )
    notification_events = db.relationship(
        "NotificationEvent",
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
        passive_deletes=True,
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
    preference = db.relationship(
        "UserPreference",
        back_populates="user",
        cascade="all, delete-orphan",
        uselist=False,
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
    """Store one active one-shot stock-price rule.

    At most one rule in each direction may exist for a user and symbol. A
    triggered rule is converted atomically into a durable ``NotificationEvent``
    and then removed; delivery history therefore does not weaken this table's
    simple cross-database uniqueness guarantee.
    """

    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "stock_symbol",
            "condition_type",
            name="uq_stock_notification_user_symbol_condition",
        ),
        db.CheckConstraint(
            "condition_type IN ('price_above', 'price_below')",
            name="ck_stock_notification_condition_type",
        ),
        db.CheckConstraint(
            "delivery_channel IN ('email', 'web_push')",
            name="ck_stock_notification_delivery_channel",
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
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    stock_symbol = db.Column(db.String(16), nullable=False, index=True)
    target_price = db.Column(db.Numeric(18, 4), nullable=False)
    condition_type = db.Column(db.String(16), nullable=False)
    delivery_channel = db.Column(
        db.String(16),
        default="email",
        server_default="email",
        nullable=False,
    )
    # Retained as a compatibility-only field for older local databases. New
    # forms and notification logic deliberately do not use position status.
    position_status = db.Column(
        db.String(16),
        default="no_position",
        server_default="no_position",
        nullable=False,
    )
    last_observed_price = db.Column(db.Numeric(18, 4), nullable=True)
    last_observed_at = db.Column(db.DateTime, nullable=True)
    # A service sets this immediately before deleting a triggered active rule.
    # Keeping the column makes in-place migration from the original model safe.
    triggered_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user = db.relationship("User", back_populates="stock_notifications")


class PushSubscription(db.Model):
    """Store one authenticated browser Push API subscription.

    ``endpoint_hash`` provides a bounded unique key even though browser push
    endpoints can be long. Revoked rows are retained so delivery history keeps
    its foreign-key target and stale devices cannot be selected again.
    """

    __table_args__ = (
        db.UniqueConstraint(
            "endpoint_hash",
            name="uq_push_subscription_endpoint_hash",
        ),
        db.CheckConstraint(
            "length(endpoint_hash) = 64",
            name="ck_push_subscription_endpoint_hash_length",
        ),
        db.CheckConstraint(
            "length(trim(endpoint)) BETWEEN 1 AND 2048",
            name="ck_push_subscription_endpoint_length",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    endpoint = db.Column(db.String(2048), nullable=False)
    endpoint_hash = db.Column(db.String(64), nullable=False)
    p256dh = db.Column(db.String(512), nullable=False)
    auth = db.Column(db.String(512), nullable=False)
    user_agent = db.Column(db.String(512), nullable=False, default="")
    revoked_at = db.Column(db.DateTime, nullable=True, index=True)
    last_seen_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user = db.relationship("User", back_populates="push_subscriptions")


class UserPreference(db.Model):
    """Persist the proposal's user-facing display/notification settings."""

    __tablename__ = "user_preference"
    __table_args__ = (
        db.CheckConstraint(
            "theme IN ('dark', 'light', 'system')",
            name="ck_user_preference_theme",
        ),
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True,
    )
    theme = db.Column(
        db.String(16),
        nullable=False,
        default="dark",
        server_default="dark",
    )
    forum_live_notifications = db.Column(
        db.Boolean,
        nullable=False,
        default=True,
        server_default="1",
    )
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user = db.relationship("User", back_populates="preference")


class NotificationEvent(db.Model):
    """Describe one immutable user-visible event independent of transport."""

    __table_args__ = (
        db.UniqueConstraint(
            "idempotency_key",
            name="uq_notification_event_idempotency_key",
        ),
        db.CheckConstraint(
            "length(trim(event_type)) BETWEEN 1 AND 64",
            name="ck_notification_event_type_length",
        ),
        db.CheckConstraint(
            "length(idempotency_key) BETWEEN 1 AND 191",
            name="ck_notification_event_idempotency_key_length",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type = db.Column(db.String(64), nullable=False, index=True)
    idempotency_key = db.Column(db.String(191), nullable=False)
    stock_symbol = db.Column(db.String(16), nullable=True, index=True)
    source_type = db.Column(db.String(64), nullable=True)
    source_id = db.Column(db.String(64), nullable=True)
    title = db.Column(db.String(255), nullable=False)
    body = db.Column(db.Text, nullable=False)
    target_url = db.Column(db.String(2048), nullable=False, default="/")
    payload = db.Column(db.JSON, nullable=False, default=dict)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)

    user = db.relationship("User", back_populates="notification_events")
    deliveries = db.relationship(
        "NotificationDelivery",
        back_populates="event",
        cascade="all, delete-orphan",
        lazy=True,
    )


class NotificationDelivery(db.Model):
    """Durable outbox delivery for one event and transport destination."""

    __table_args__ = (
        db.UniqueConstraint(
            "event_id",
            "channel",
            "destination_key",
            name="uq_notification_delivery_event_channel_destination",
        ),
        db.CheckConstraint(
            "channel IN ('email', 'web_push')",
            name="ck_notification_delivery_channel",
        ),
        db.CheckConstraint(
            "status IN ('pending', 'processing', 'retry', 'delivered', "
            "'permanent_failure')",
            name="ck_notification_delivery_status",
        ),
        db.CheckConstraint(
            "attempt_count >= 0",
            name="ck_notification_delivery_attempt_count",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(
        db.Integer,
        db.ForeignKey("notification_event.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    push_subscription_id = db.Column(
        db.Integer,
        db.ForeignKey("push_subscription.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    channel = db.Column(db.String(16), nullable=False)
    destination_key = db.Column(db.String(191), nullable=False)
    # A destination snapshot keeps retries durable even after an email change
    # or browser subscription revocation.
    destination = db.Column(db.JSON, nullable=False)
    status = db.Column(
        db.String(24),
        default="pending",
        server_default="pending",
        nullable=False,
        index=True,
    )
    attempt_count = db.Column(db.Integer, default=0, server_default="0", nullable=False)
    next_attempt_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    claimed_at = db.Column(db.DateTime, nullable=True)
    delivered_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.String(1000), nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    event = db.relationship("NotificationEvent", back_populates="deliveries")
    push_subscription = db.relationship("PushSubscription")


class StockSignalState(db.Model):
    """Persist the last aggregate BUY state for restart-safe transitions."""

    symbol = db.Column(db.String(16), primary_key=True)
    is_buy = db.Column(db.Boolean, nullable=False)
    observed_at = db.Column(db.DateTime, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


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
        db.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_symbol_request_status",
        ),
        db.CheckConstraint(
            "resolution_note IS NULL OR length(resolution_note) <= 500",
            name="ck_symbol_request_resolution_note_length",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    symbol = db.Column(db.String(16), nullable=False, index=True)
    company_name = db.Column(db.String(255), nullable=False)
    status = db.Column(
        db.String(16),
        nullable=False,
        default="pending",
        server_default="pending",
        index=True,
    )
    resolution_note = db.Column(db.String(500), nullable=True)
    resolved_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    user = db.relationship("User", back_populates="symbol_requests")


class BugReport(db.Model):
    """Persist one support request and its retained resolution state.

    The user/timestamp pair is the natural record key requested by the
    product. ``id`` remains as an internal surrogate identifier so admin
    actions and notification source references use stable, short URLs. If the
    reporting account is later deleted, ``user_id`` becomes ``NULL`` while the
    report text and resolution history remain available to administrators.
    """

    __table_args__ = (
        db.UniqueConstraint(
            "idempotency_key",
            name="uq_bug_report_idempotency_key",
        ),
        db.UniqueConstraint(
            "user_id",
            "created_at",
            name="uq_bug_report_user_created_at",
        ),
        db.CheckConstraint(
            "(fixed IS NULL AND closed_at IS NULL AND resolution_note IS NULL) OR "
            "(fixed = TRUE AND closed_at IS NOT NULL)",
            name="ck_bug_report_resolution_state",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    idempotency_key = db.Column(db.String(64), nullable=False)
    description = db.Column(db.Text, nullable=False)
    page_url = db.Column(db.String(2048), nullable=False, default="")
    user_agent = db.Column(db.String(512), nullable=False, default="")
    delivery_status = db.Column(db.String(32), nullable=False, default="pending")
    fixed = db.Column(db.Boolean, nullable=True, default=None, index=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    closed_at = db.Column(db.DateTime, nullable=True)
    resolution_note = db.Column(db.Text, nullable=True)
    delivered_at = db.Column(db.DateTime, nullable=True)

    user = db.relationship("User", back_populates="bug_reports")
