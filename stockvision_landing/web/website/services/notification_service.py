from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from .. import db
from ..models import StockNotification, utc_now

MAX_NOTIFICATIONS_PER_USER = 10
CONDITION_TYPES = ("price_above", "price_below")
POSITION_STATUSES = ("no_position", "has_position")

_CONDITION_LABELS_HEBREW = {
    "price_above": "עלה מעל",
    "price_below": "ירד מתחת ל-",
}
_PENDING_CONDITION_LABELS_HEBREW = {
    "price_above": "יעבור מעל",
    "price_below": "ירד מתחת ל-",
}


class NotificationValidationError(ValueError):
    """Raised when a stock-notification request fails a defined business rule.

    :param code: Stable machine-readable error code identifying the failure.
    :param message: Human-readable detail, primarily useful for logs/tests.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def ensure_read_at_column() -> None:
    """Add the ``read_at`` column to an existing ``stock_notification`` table.

    :param: None. The active Flask-SQLAlchemy engine supplies the connection.
    :return: None. A missing column is added in place; an up-to-date database
        is left unchanged.
    """
    columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("stock_notification")
    }
    if "read_at" in columns:
        return
    db.session.execute(
        text("ALTER TABLE stock_notification ADD COLUMN read_at DATETIME")
    )
    db.session.commit()


def _parse_target_price(raw_value: object) -> Decimal:
    """Parse and validate a submitted target price.

    :param raw_value: Untrusted form value supplied for the target price.
    :return: A positive :class:`~decimal.Decimal` target price.
    :raises NotificationValidationError: If the value is missing, malformed,
        or not strictly positive.
    """
    try:
        price = Decimal(str(raw_value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise NotificationValidationError(
            "invalid_target_price",
            "Target price must be a positive number.",
        ) from exc
    if price <= 0:
        raise NotificationValidationError(
            "invalid_target_price",
            "Target price must be a positive number.",
        )
    return price


def create_stock_notification(
    user_id: int,
    stock_symbol: str,
    target_price: object,
    condition_type: str,
    position_status: str,
) -> StockNotification:
    """Validate and persist one one-shot stock-price notification rule.

    :param user_id: Identifier of the authenticated owner of the new rule.
    :param stock_symbol: Normalized stock symbol the rule watches.
    :param target_price: Untrusted target price submitted by the user.
    :param condition_type: Either ``"price_above"`` or ``"price_below"``.
    :param position_status: Either ``"no_position"`` or ``"has_position"``.
    :return: The persisted :class:`StockNotification` row.
    :raises NotificationValidationError: If any field is invalid, the user
        already has :data:`MAX_NOTIFICATIONS_PER_USER` rules, or an identical
        rule already exists for this user.
    """
    if condition_type not in CONDITION_TYPES:
        raise NotificationValidationError(
            "invalid_condition_type",
            "condition_type must be price_above or price_below.",
        )
    if position_status not in POSITION_STATUSES:
        raise NotificationValidationError(
            "invalid_position_status",
            "position_status must be no_position or has_position.",
        )
    price = _parse_target_price(target_price)

    existing_count = StockNotification.query.filter_by(user_id=user_id).count()
    if existing_count >= MAX_NOTIFICATIONS_PER_USER:
        raise NotificationValidationError(
            "notification_limit_reached",
            f"A user may hold at most {MAX_NOTIFICATIONS_PER_USER} notifications.",
        )

    notification = StockNotification(
        user_id=user_id,
        stock_symbol=stock_symbol,
        target_price=price,
        condition_type=condition_type,
        position_status=position_status,
    )
    db.session.add(notification)
    try:
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        raise NotificationValidationError(
            "duplicate_notification",
            "An identical notification already exists for this user.",
        ) from exc
    return notification


def list_notifications_for_user(user_id: int) -> list[StockNotification]:
    """Return one user's notification rules, most recently defined first.

    Includes rules that have not triggered yet, so a user can see what they
    configured even before it fires. Callers distinguish status with each
    row's ``triggered_at``.

    :param user_id: Identifier of the authenticated notification owner.
    :return: All of this user's :class:`StockNotification` rows ordered by
        ``created_at`` descending.
    """
    return (
        StockNotification.query.filter(StockNotification.user_id == user_id)
        .order_by(StockNotification.created_at.desc())
        .all()
    )


def count_unread_notifications(user_id: int) -> int:
    """Count one user's triggered notifications that are not yet read.

    :param user_id: Identifier of the authenticated notification owner.
    :return: The number of triggered rows with a null ``read_at``.
    """
    return StockNotification.query.filter(
        StockNotification.user_id == user_id,
        StockNotification.triggered_at.isnot(None),
        StockNotification.read_at.is_(None),
    ).count()


def mark_notification_read(user_id: int, notification_id: int) -> bool:
    """Mark one of a user's own notifications as read.

    :param user_id: Identifier of the authenticated caller, used to scope
        the lookup so a user can never mark another user's row.
    :param notification_id: Primary key of the notification to mark read.
    :return: True when a matching notification was found (already read or
        just marked), False when no such notification belongs to this user.
    """
    notification = StockNotification.query.filter_by(
        id=notification_id,
        user_id=user_id,
    ).first()
    if notification is None:
        return False
    if notification.read_at is None:
        notification.read_at = utc_now()
        db.session.commit()
    return True


def delete_notifications_for_user_symbol(user_id: int, stock_symbol: str) -> int:
    """Queue deletion of one user's notifications for one stock symbol.

    Does not commit; intended to run inside a caller-managed transaction,
    such as the watchlist-removal route deleting the watchlist row in the
    same commit.

    :param user_id: Identifier of the notification owner.
    :param stock_symbol: Stock symbol whose notifications are removed.
    :return: The number of rows queued for deletion.
    """
    return StockNotification.query.filter_by(
        user_id=user_id,
        stock_symbol=stock_symbol,
    ).delete()


def delete_notifications_for_symbol(stock_symbol: str) -> int:
    """Queue deletion of every user's notifications for one stock symbol.

    Does not commit; intended to run inside a caller-managed transaction,
    such as an administrator deactivating the symbol site-wide.

    :param stock_symbol: Stock symbol whose notifications are removed for
        every user.
    :return: The number of rows queued for deletion.
    """
    return StockNotification.query.filter_by(stock_symbol=stock_symbol).delete()


def format_notification_message(notification: StockNotification) -> str:
    """Build the Hebrew display text for one triggered notification.

    :param notification: A triggered :class:`StockNotification` row.
    :return: A short Hebrew sentence describing the price crossing.
    """
    label = _CONDITION_LABELS_HEBREW[notification.condition_type]
    return f"{notification.stock_symbol} {label} {notification.target_price}$"


def format_pending_message(notification: StockNotification) -> str:
    """Build the Hebrew display text for a not-yet-triggered notification rule.

    :param notification: An untriggered :class:`StockNotification` row.
    :return: A short Hebrew sentence describing what the rule is waiting for.
    """
    label = _PENDING_CONDITION_LABELS_HEBREW[notification.condition_type]
    return f"ממתין: {notification.stock_symbol} {label} {notification.target_price}$"


class NotificationEvaluator:
    """Observer that evaluates one-shot stock-price notification rules.

    Registered with :class:`~website.services.live_prediction_service.LivePredictionService`
    so it is called once per live-prediction cycle with only that cycle's
    updated close prices, instead of polling the database on its own
    schedule.
    """

    def __init__(self, logger: logging.Logger | None = None) -> None:
        """Create an evaluator bound to an optional logger.

        :param logger: Logger used to report evaluation results; defaults to
            a module-level logger when omitted.
        :return: None.
        """
        self.logger = logger or logging.getLogger(__name__)

    def on_prices_updated(self, prices: dict[str, float]) -> None:
        """Evaluate pending notifications against one cycle's new prices.

        Only rows for the symbols present in ``prices`` are queried, and only
        rows that have not already triggered. A rule fires the first time its
        target is crossed relative to its previously observed price; the very
        first observation for a rule only records a baseline so a rule
        created after the price already passed its target does not fire
        immediately.

        :param prices: Mapping of stock symbol to newly observed close price,
            covering only the symbols updated in this cycle.
        :return: None. Crossed rules are marked triggered and committed.
        """
        if not prices:
            return

        pending = StockNotification.query.filter(
            StockNotification.stock_symbol.in_(prices.keys()),
            StockNotification.triggered_at.is_(None),
        ).all()
        if not pending:
            return

        triggered_count = 0
        for notification in pending:
            new_price = prices.get(notification.stock_symbol)
            if new_price is None:
                continue

            previous_price = (
                float(notification.last_observed_price)
                if notification.last_observed_price is not None
                else None
            )
            target = float(notification.target_price)
            crossed = False
            if previous_price is not None:
                if notification.condition_type == "price_above":
                    crossed = previous_price < target <= new_price
                else:
                    crossed = previous_price > target >= new_price

            notification.last_observed_price = new_price
            if crossed:
                notification.triggered_at = utc_now()
                triggered_count += 1

        db.session.commit()
        if triggered_count:
            self.logger.info(
                "Triggered %d stock-price notification(s)",
                triggered_count,
            )
