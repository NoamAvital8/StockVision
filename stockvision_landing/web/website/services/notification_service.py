"""Durable domain logic for stock, BUY, forum, support, and system events."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable
from urllib.parse import urlparse

from sqlalchemy.exc import IntegrityError

from .. import db
from ..models import (
    BuySignalSubscription,
    ManagedSymbol,
    NotificationDelivery,
    NotificationEvent,
    PushSubscription,
    StockNotification,
    StockSignalState,
    User,
    Watchlist,
    utc_now,
)
from .live_prediction_service import prediction_is_buy


MAX_STOCK_NOTIFICATIONS = 10
PRICE_QUANTUM = Decimal("0.0001")
TARGET_PRICE_QUANTUM = Decimal("0.01")
MAX_PRICE = Decimal("99999999999999.9999")
STOCK_SYMBOL_PATTERN = re.compile(r"^[A-Z][A-Z0-9.-]{0,15}$")
PUSH_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")

PRICE_ABOVE = "price_above"
PRICE_BELOW = "price_below"
EMAIL_CHANNEL = "email"
WEB_PUSH_CHANNEL = "web_push"
CONDITION_TYPES = frozenset({PRICE_ABOVE, PRICE_BELOW})
DELIVERY_CHANNELS = frozenset({EMAIL_CHANNEL, WEB_PUSH_CHANNEL})
CONDITION_LABELS = {
    PRICE_ABOVE: "המחיר עולה מעל ל-",
    PRICE_BELOW: "המחיר יורד מתחת ל-",
}

PRICE_CROSSED_EVENT = "price_crossed"
BUY_SIGNAL_EVENT = "buy_signal"
STOCK_REMOVED_EVENT = "stock_removed"
FORUM_POST_COMMENT_EVENT = "forum_post_comment"
FORUM_COMMENT_REPLY_EVENT = "forum_comment_reply"
CHAT_MESSAGE_EVENT = "chat_message_received"
BUG_REPORT_FIXED_EVENT = "bug_report_fixed"


class NotificationDomainError(ValueError):
    """Base class for expected user-facing notification failures."""

    code = "notification_error"


class NotificationValidationError(NotificationDomainError):
    """Raised when submitted notification data is malformed."""

    code = "invalid_notification"


class InactiveStockError(NotificationDomainError):
    """Raised when a rule targets a stock that is not currently available."""

    code = "inactive_stock"


class DuplicateStockNotificationError(NotificationDomainError):
    """Raised for a second rule in the same user/symbol/direction slot."""

    code = "duplicate_stock_notification"


class StockNotificationLimitError(NotificationDomainError):
    """Raised when a user already owns ten active price rules."""

    code = "stock_notification_limit"


class WebPushUnavailableError(NotificationDomainError):
    """Raised when web delivery is selected without an active subscription."""

    code = "web_push_unavailable"


class NotificationNotFoundError(NotificationDomainError):
    """Raised when an owned rule or subscription cannot be found."""

    code = "notification_not_found"


def _normalize_symbol(value: object) -> str:
    if not isinstance(value, str):
        raise NotificationValidationError("Stock symbol must be text.")
    symbol = value.strip().upper()
    if not STOCK_SYMBOL_PATTERN.fullmatch(symbol):
        raise NotificationValidationError("The stock symbol is invalid.")
    return symbol


def _normalize_price(value: object) -> Decimal:
    """Parse one observed market price to the internal four-decimal
    precision used for crossing comparisons. Not for user-submitted rule
    targets - see _normalize_target_price for the stricter, rejecting
    validation a person's own typed-in price goes through instead.
    :param value: Raw observed price from a live prediction publication.
    :return: A positive Decimal quantized to PRICE_QUANTUM.
    :raises NotificationValidationError: If value is not a finite,
        positive number within the supported range.
    """
    if isinstance(value, bool):
        raise NotificationValidationError("Target price must be numeric.")
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise NotificationValidationError("Target price must be numeric.") from None
    if not price.is_finite() or price <= 0 or price > MAX_PRICE:
        raise NotificationValidationError("Target price must be positive.")
    normalized = price.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)
    if normalized <= 0:
        raise NotificationValidationError("Target price is below supported precision.")
    return normalized


def _normalize_target_price(value: object) -> Decimal:
    """Parse and validate one user-submitted price-rule target.
    Unlike _normalize_price (used for live market observations, which are
    always well-formed numbers from the prediction feed), this rejects a
    value with more than two digits after the decimal point outright
    instead of silently rounding it away - a typed-in "123.456789" is
    almost always a mistake, and silently keeping only "123.46" of it
    would set a rule at a price the user never actually asked for.
    :param value: Raw target_price form field submitted by the user.
    :return: A positive Decimal quantized to TARGET_PRICE_QUANTUM.
    :raises NotificationValidationError: If value is not a finite,
        positive number within the supported range, or has more than two
        digits after the decimal point.
    """
    if isinstance(value, bool):
        raise NotificationValidationError("Target price must be numeric.")
    try:
        price = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise NotificationValidationError("Target price must be numeric.") from None
    if not price.is_finite() or price <= 0 or price > MAX_PRICE:
        raise NotificationValidationError("Target price must be positive.")
    # normalize() strips insignificant trailing zeros first, so a pasted
    # "123.4500" is treated as two decimal digits, not four; only a value
    # with genuine extra precision like "123.456" is rejected.
    if price.normalize().as_tuple().exponent < -2:
        raise NotificationValidationError(
            "Target price supports at most 2 digits after the decimal point."
        )
    normalized = price.quantize(TARGET_PRICE_QUANTUM, rounding=ROUND_HALF_UP)
    if normalized <= 0:
        raise NotificationValidationError("Target price is below supported precision.")
    return normalized


def _normalize_timestamp(value: datetime | None) -> datetime:
    moment = value or utc_now()
    if not isinstance(moment, datetime):
        raise NotificationValidationError("Observation time must be a datetime.")
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def _lock_user(user_id: int) -> User:
    user = (
        User.query.filter_by(id=user_id)
        .with_for_update()
        .first()
    )
    if user is None:
        raise NotificationNotFoundError("The notification owner does not exist.")
    return user


def _validate_condition(condition_type: object) -> str:
    if not isinstance(condition_type, str):
        raise NotificationValidationError("Notification direction is required.")
    normalized = condition_type.strip()
    if normalized not in CONDITION_TYPES:
        raise NotificationValidationError("Notification direction is invalid.")
    return normalized


def _validate_channel(channel: object) -> str:
    if not isinstance(channel, str):
        raise NotificationValidationError("Delivery channel is required.")
    normalized = channel.strip()
    if normalized not in DELIVERY_CHANNELS:
        raise NotificationValidationError("Delivery channel is invalid.")
    return normalized


def user_has_active_push_subscription(user_id: int) -> bool:
    """Return whether a user currently owns at least one live push endpoint."""

    return (
        PushSubscription.query.filter_by(user_id=user_id, revoked_at=None).first()
        is not None
    )


def user_follows_all_buy_signals(user_id: int) -> bool:
    """Return whether a user opted into future BUY signals for all stocks."""

    return db.session.get(BuySignalSubscription, user_id) is not None


def follow_all_buy_signals(
    user_id: int,
    *,
    commit: bool = True,
) -> BuySignalSubscription:
    """Idempotently opt a user into grouped BUY signals for every stock."""

    user = _lock_user(user_id)
    subscription = db.session.get(BuySignalSubscription, user.id)
    if subscription is None:
        subscription = BuySignalSubscription(user_id=user.id)
        db.session.add(subscription)
    try:
        if commit:
            db.session.commit()
        else:
            db.session.flush()
    except IntegrityError:
        if not commit:
            raise
        db.session.rollback()
        subscription = db.session.get(BuySignalSubscription, user.id)
        if subscription is None:
            raise
    return subscription


def unfollow_all_buy_signals(
    user_id: int,
    *,
    commit: bool = True,
) -> None:
    """Idempotently stop a user's all-stock BUY subscription."""

    user = _lock_user(user_id)
    subscription = db.session.get(BuySignalSubscription, user.id)
    if subscription is not None:
        db.session.delete(subscription)
    if commit:
        db.session.commit()
    else:
        db.session.flush()


def register_push_subscription(
    user_id: int,
    endpoint: object,
    p256dh: object,
    auth: object,
    *,
    user_agent: str = "",
    commit: bool = True,
) -> PushSubscription:
    """Create or refresh one authenticated browser Push API subscription."""

    _lock_user(user_id)
    if not isinstance(endpoint, str):
        raise NotificationValidationError("Push endpoint must be text.")
    normalized_endpoint = endpoint.strip()
    parsed = urlparse(normalized_endpoint)
    if (
        not normalized_endpoint
        or len(normalized_endpoint) > 2048
        or parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise NotificationValidationError("Push endpoint must be a valid HTTPS URL.")

    normalized_keys: list[str] = []
    for label, value in (("p256dh", p256dh), ("auth", auth)):
        if not isinstance(value, str):
            raise NotificationValidationError(f"Push {label} key must be text.")
        key = value.strip()
        if not 8 <= len(key) <= 512 or not PUSH_KEY_PATTERN.fullmatch(key):
            raise NotificationValidationError(f"Push {label} key is invalid.")
        normalized_keys.append(key)

    endpoint_hash = hashlib.sha256(normalized_endpoint.encode("utf-8")).hexdigest()
    subscription = PushSubscription.query.filter_by(
        endpoint_hash=endpoint_hash,
    ).first()
    if subscription is None:
        subscription = PushSubscription(
            user_id=user_id,
            endpoint=normalized_endpoint,
            endpoint_hash=endpoint_hash,
            p256dh=normalized_keys[0],
            auth=normalized_keys[1],
        )
        db.session.add(subscription)
    else:
        # An explicit subscribe call proves control of this browser endpoint.
        # Rebinding prevents a shared device from continuing to notify a user
        # who has logged out before a different account opted in.
        subscription.user_id = user_id
        subscription.endpoint = normalized_endpoint
        subscription.p256dh = normalized_keys[0]
        subscription.auth = normalized_keys[1]
        subscription.revoked_at = None
    subscription.user_agent = str(user_agent or "")[:512]
    subscription.last_seen_at = utc_now()
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return subscription


def revoke_push_subscription(
    user_id: int,
    endpoint: object,
    *,
    commit: bool = True,
) -> PushSubscription:
    """Revoke one current user's browser endpoint without deleting history."""

    if not isinstance(endpoint, str) or not endpoint.strip():
        raise NotificationValidationError("Push endpoint is required.")
    endpoint_hash = hashlib.sha256(endpoint.strip().encode("utf-8")).hexdigest()
    subscription = PushSubscription.query.filter_by(
        user_id=user_id,
        endpoint_hash=endpoint_hash,
        revoked_at=None,
    ).first()
    if subscription is None:
        raise NotificationNotFoundError("Push subscription was not found.")
    subscription.revoked_at = utc_now()
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return subscription


def active_stock_notification_count(user_id: int) -> int:
    """Return the number of pending one-shot price rules for a user."""

    return StockNotification.query.filter_by(
        user_id=user_id,
        triggered_at=None,
    ).count()


def create_stock_notification(
    user_id: int,
    symbol: object,
    target_price: object,
    condition_type: object,
    delivery_channel: object,
    *,
    commit: bool = True,
) -> StockNotification:
    """Persist one active rule while enforcing uniqueness and the ten-rule cap."""

    normalized_symbol = _normalize_symbol(symbol)
    normalized_price = _normalize_target_price(target_price)
    normalized_condition = _validate_condition(condition_type)
    normalized_channel = _validate_channel(delivery_channel)
    user = _lock_user(user_id)

    managed = db.session.get(ManagedSymbol, normalized_symbol)
    if managed is None or not managed.is_active:
        raise InactiveStockError("Notifications require an active site stock.")
    if (
        normalized_channel == WEB_PUSH_CHANNEL
        and not user_has_active_push_subscription(user.id)
    ):
        raise WebPushUnavailableError(
            "Enable notifications in the installed web app before selecting web push."
        )

    existing = StockNotification.query.filter_by(
        user_id=user.id,
        stock_symbol=normalized_symbol,
        condition_type=normalized_condition,
    ).first()
    if existing is not None and existing.triggered_at is None:
        raise DuplicateStockNotificationError(
            "Only one notification in each direction is allowed per stock."
        )
    if existing is not None:
        # Completed legacy rows predate the active-rule/outbox design.
        db.session.delete(existing)
        db.session.flush()

    if active_stock_notification_count(user.id) >= MAX_STOCK_NOTIFICATIONS:
        raise StockNotificationLimitError(
            f"A user may have at most {MAX_STOCK_NOTIFICATIONS} stock notifications."
        )

    notification = StockNotification(
        user_id=user.id,
        stock_symbol=normalized_symbol,
        target_price=normalized_price,
        condition_type=normalized_condition,
        delivery_channel=normalized_channel,
        position_status="no_position",
    )
    db.session.add(notification)
    try:
        if commit:
            db.session.commit()
        else:
            db.session.flush()
    except IntegrityError as exc:
        db.session.rollback()
        raise DuplicateStockNotificationError(
            "Only one notification in each direction is allowed per stock."
        ) from exc
    return notification


def delete_stock_notification(
    user_id: int,
    notification_id: int,
    *,
    commit: bool = True,
) -> None:
    """Delete one active rule owned by the authenticated user."""

    notification = StockNotification.query.filter_by(
        id=notification_id,
        user_id=user_id,
    ).first()
    if notification is None:
        raise NotificationNotFoundError("Stock notification was not found.")
    db.session.delete(notification)
    if commit:
        db.session.commit()
    else:
        db.session.flush()


def _active_push_subscriptions(user_id: int) -> list[PushSubscription]:
    return (
        PushSubscription.query.filter_by(user_id=user_id, revoked_at=None)
        .order_by(PushSubscription.id.asc())
        .all()
    )


def _create_event(
    *,
    user: User,
    event_type: str,
    idempotency_key: str,
    title: str,
    body: str,
    target_url: str,
    channels: Iterable[str],
    stock_symbol: str | None = None,
    source_type: str | None = None,
    source_id: str | None = None,
    payload: dict[str, object] | None = None,
    fallback_email_when_push_unavailable: bool = False,
) -> tuple[NotificationEvent, bool]:
    """Create one event and all destination snapshots in the current transaction."""

    key = str(idempotency_key or "").strip()
    if not key or len(key) > 191:
        raise NotificationValidationError("Event idempotency key is invalid.")
    existing = NotificationEvent.query.filter_by(idempotency_key=key).first()
    if existing is not None:
        return existing, False

    normalized_event_type = str(event_type or "").strip()
    if not normalized_event_type or len(normalized_event_type) > 64:
        raise NotificationValidationError("Notification event type is invalid.")
    normalized_channels = {_validate_channel(channel) for channel in channels}
    if not normalized_channels:
        raise NotificationValidationError("At least one delivery channel is required.")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 255:
        raise NotificationValidationError("Notification title is invalid.")
    if not isinstance(body, str) or not body.strip():
        raise NotificationValidationError("Notification body is required.")
    if not isinstance(target_url, str) or not target_url.startswith("/") or target_url.startswith("//"):
        raise NotificationValidationError("Notification target URL must be local.")

    event = NotificationEvent(
        user_id=user.id,
        event_type=normalized_event_type,
        idempotency_key=key,
        stock_symbol=stock_symbol,
        source_type=source_type,
        source_id=str(source_id) if source_id is not None else None,
        title=title.strip(),
        body=body.strip(),
        target_url=target_url,
        payload=payload or {},
    )
    db.session.add(event)
    db.session.flush()

    if EMAIL_CHANNEL in normalized_channels:
        email = user.email.strip().lower()
        email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()
        db.session.add(
            NotificationDelivery(
                event_id=event.id,
                channel=EMAIL_CHANNEL,
                destination_key=f"email:{email_hash}",
                destination={"email": email},
            )
        )

    subscriptions: list[PushSubscription] = []
    if WEB_PUSH_CHANNEL in normalized_channels:
        subscriptions = _active_push_subscriptions(user.id)
        for subscription in subscriptions:
            db.session.add(
                NotificationDelivery(
                    event_id=event.id,
                    push_subscription_id=subscription.id,
                    channel=WEB_PUSH_CHANNEL,
                    destination_key=f"push:{subscription.endpoint_hash}",
                    destination={
                        "endpoint": subscription.endpoint,
                        "keys": {
                            "p256dh": subscription.p256dh,
                            "auth": subscription.auth,
                        },
                    },
                )
            )
    if (
        WEB_PUSH_CHANNEL in normalized_channels
        and not subscriptions
        and fallback_email_when_push_unavailable
        and EMAIL_CHANNEL not in normalized_channels
    ):
        email = user.email.strip().lower()
        email_hash = hashlib.sha256(email.encode("utf-8")).hexdigest()
        db.session.add(
            NotificationDelivery(
                event_id=event.id,
                channel=EMAIL_CHANNEL,
                destination_key=f"email:{email_hash}",
                destination={"email": email},
            )
        )
    return event, True


def queue_notification_event(
    *,
    user_id: int,
    event_type: str,
    idempotency_key: str,
    title: str,
    body: str,
    target_url: str,
    channels: Iterable[str],
    stock_symbol: str | None = None,
    source_type: str | None = None,
    source_id: str | None = None,
    payload: dict[str, object] | None = None,
    fallback_email_when_push_unavailable: bool = False,
    commit: bool = True,
) -> NotificationEvent:
    """Public reusable outbox entry point for forum and system events."""

    user = _lock_user(user_id)
    event, _ = _create_event(
        user=user,
        event_type=event_type,
        idempotency_key=idempotency_key,
        title=title,
        body=body,
        target_url=target_url,
        channels=channels,
        stock_symbol=stock_symbol,
        source_type=source_type,
        source_id=source_id,
        payload=payload,
        fallback_email_when_push_unavailable=fallback_email_when_push_unavailable,
    )
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return event


def evaluate_price_crossings(
    symbol: object,
    current_price: object,
    observed_at: datetime,
    *,
    commit: bool = True,
) -> list[NotificationEvent]:
    """Evaluate a completed price observation and consume crossed rules.

    Each price rule is one-shot. A real threshold crossing creates its durable
    notification event and delivery rows, then deletes the active
    ``StockNotification`` in the same transaction. The event remains as the
    audit/delivery record, while another alert requires a new active rule.
    """

    normalized_symbol = _normalize_symbol(symbol)
    price = _normalize_price(current_price)
    moment = _normalize_timestamp(observed_at)
    rules = (
        StockNotification.query.filter_by(
            stock_symbol=normalized_symbol,
            triggered_at=None,
        )
        .order_by(StockNotification.id.asc())
        .with_for_update(skip_locked=True)
        .all()
    )
    events: list[NotificationEvent] = []
    for rule in rules:
        if rule.last_observed_at is not None and moment <= rule.last_observed_at:
            continue
        previous = rule.last_observed_price
        crossed = False
        if previous is not None:
            if rule.condition_type == PRICE_ABOVE:
                crossed = previous <= rule.target_price and price > rule.target_price
            else:
                crossed = previous >= rule.target_price and price < rule.target_price
        if not crossed:
            rule.last_observed_price = price
            rule.last_observed_at = moment
            continue

        direction_text = "עלה מעל" if rule.condition_type == PRICE_ABOVE else "ירד מתחת"
        event, _ = _create_event(
            user=rule.user,
            event_type=PRICE_CROSSED_EVENT,
            idempotency_key=(
                f"price:{rule.id}:{moment.isoformat(timespec='microseconds')}"
            ),
            title=f"התראת מחיר עבור {normalized_symbol}",
            body=(
                f"מחיר {normalized_symbol} {direction_text} ל-{rule.target_price:.4f}. "
                f"המחיר האחרון הוא {price:.4f}."
            ),
            target_url=f"/stocks/{normalized_symbol}",
            channels=(rule.delivery_channel,),
            stock_symbol=normalized_symbol,
            source_type="stock_notification",
            source_id=str(rule.id),
            payload={
                "rule_id": rule.id,
                "condition_type": rule.condition_type,
                "target_price": str(rule.target_price),
                "previous_price": str(previous),
                "current_price": str(price),
                "observed_at": moment.isoformat(),
            },
        )
        rule.triggered_at = moment
        events.append(event)
        db.session.delete(rule)

    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return events


def evaluate_buy_transition(
    symbol: object,
    is_buy: bool,
    observed_at: datetime,
    *,
    commit: bool = True,
) -> list[NotificationEvent]:
    """Persist aggregate signal state and fan out only non-BUY to BUY edges."""

    normalized_symbol = _normalize_symbol(symbol)
    if not isinstance(is_buy, bool):
        raise NotificationValidationError("BUY state must be boolean.")
    moment = _normalize_timestamp(observed_at)
    transitioned_to_buy = _record_buy_signal_state(
        normalized_symbol,
        is_buy,
        moment,
    )
    events = (
        queue_grouped_buy_signal_events(
            (normalized_symbol,),
            moment,
            operation_key=(
                f"transition:{normalized_symbol}:"
                f"{moment.isoformat(timespec='microseconds')}"
            ),
            commit=False,
        )
        if transitioned_to_buy
        else []
    )
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return events


def _record_buy_signal_state(
    normalized_symbol: str,
    is_buy: bool,
    moment: datetime,
) -> bool:
    """Store one aggregate signal state and report a fresh BUY transition."""
    state = (
        StockSignalState.query.filter_by(symbol=normalized_symbol)
        .with_for_update()
        .first()
    )
    if state is None:
        db.session.add(
            StockSignalState(
                symbol=normalized_symbol,
                is_buy=is_buy,
                observed_at=moment,
            )
        )
        db.session.flush()
        return False
    if moment <= state.observed_at:
        return False

    transitioned_to_buy = not state.is_buy and is_buy
    state.is_buy = is_buy
    state.observed_at = moment
    return transitioned_to_buy


def queue_grouped_buy_signal_events(
    symbols: Iterable[object],
    observed_at: datetime,
    *,
    operation_key: str | None = None,
    commit: bool = True,
) -> list[NotificationEvent]:
    """Queue one BUY digest per affected watchlist or all-stock follower."""

    moment = _normalize_timestamp(observed_at)
    normalized_symbols = sorted({_normalize_symbol(symbol) for symbol in symbols})
    if not normalized_symbols:
        return []

    batch_digest = hashlib.sha256(
        str(operation_key or moment.isoformat(timespec="microseconds")).encode("utf-8")
    ).hexdigest()
    watched = (
        Watchlist.query.filter(Watchlist.stock_symbol.in_(normalized_symbols))
        .order_by(Watchlist.user_id.asc(), Watchlist.stock_symbol.asc())
        .all()
    )
    grouped: dict[int, set[str]] = defaultdict(set)
    for item in watched:
        grouped[item.user_id].add(item.stock_symbol)
    follow_all_user_ids = {
        user_id
        for (user_id,) in db.session.query(BuySignalSubscription.user_id)
        .order_by(BuySignalSubscription.user_id.asc())
        .all()
    }
    for user_id in follow_all_user_ids:
        grouped[user_id].update(normalized_symbols)

    events: list[NotificationEvent] = []
    try:
        for user_id in sorted(grouped):
            user = _lock_user(user_id)
            user_symbols = sorted(grouped[user_id])
            symbol_count = len(user_symbols)
            single_symbol = user_symbols[0] if symbol_count == 1 else None
            if single_symbol is not None:
                title = f"אות BUY עבור {single_symbol}"
                body = f"המניה {single_symbol} קיבלה כעת אות BUY."
                target_url = f"/stocks/{single_symbol}"
            else:
                title = f"{symbol_count} מניות קיבלו אות BUY"
                if user.id in follow_all_user_ids:
                    body = (
                        f"{symbol_count} מניות קיבלו כעת אות BUY: "
                        f"{', '.join(user_symbols)}."
                    )
                    target_url = "/stocks"
                else:
                    body = (
                        f"{symbol_count} מניות ברשימת המעקב שלך קיבלו כעת אות BUY: "
                        f"{', '.join(user_symbols)}."
                    )
                    target_url = "/watchlist"
            channel = (
                WEB_PUSH_CHANNEL
                if user_has_active_push_subscription(user.id)
                else EMAIL_CHANNEL
            )
            event, created = _create_event(
                user=user,
                event_type=BUY_SIGNAL_EVENT,
                idempotency_key=f"buy-batch:{batch_digest}:{user.id}",
                title=title,
                body=body,
                target_url=target_url,
                channels=(channel,),
                stock_symbol=single_symbol,
                source_type="buy_signal_batch",
                source_id=batch_digest,
                payload={
                    "is_buy": True,
                    "symbol_count": symbol_count,
                    "symbols": user_symbols,
                    "scope": (
                        "all_stocks"
                        if user.id in follow_all_user_ids
                        else "watchlist"
                    ),
                    "observed_at": moment.isoformat(),
                },
                fallback_email_when_push_unavailable=True,
            )
            if created:
                events.append(event)

        if commit:
            db.session.commit()
        else:
            db.session.flush()
    except Exception:
        if commit:
            db.session.rollback()
        raise
    return events


def evaluate_prediction_publication(
    prediction_updates: Mapping[str, Mapping[str, object]],
    observed_at: datetime,
    *,
    commit: bool = True,
) -> list[NotificationEvent]:
    """Evaluate every price and aggregate BUY edge in one published batch.

    The prediction worker calls this only after its snapshot is atomically
    persisted. All generated outbox rows and rule/state changes then share one
    database transaction, so a partial batch is never visible to dispatchers.
    """

    if not isinstance(prediction_updates, Mapping):
        raise NotificationValidationError("Prediction updates must be a mapping.")
    events: list[NotificationEvent] = []
    transitioned_buy_symbols: list[str] = []
    try:
        for symbol, prediction in prediction_updates.items():
            if not isinstance(prediction, Mapping):
                raise NotificationValidationError(
                    "Each published prediction must be a mapping."
                )
            close_price = prediction.get("close")
            if close_price is None:
                continue
            events.extend(
                evaluate_price_crossings(
                    symbol,
                    close_price,
                    observed_at,
                    commit=False,
                )
            )
            pairs = prediction.get("pairs", {})
            if not isinstance(pairs, Mapping):
                raise NotificationValidationError(
                    "Published prediction pairs must be a mapping."
                )
            is_buy = any(
                isinstance(pair, Mapping)
                and prediction_is_buy(
                    pair.get("meta_score"),
                    pair.get("cutoff"),
                )
                for pair in pairs.values()
            )
            normalized_symbol = _normalize_symbol(symbol)
            if _record_buy_signal_state(
                normalized_symbol,
                is_buy,
                _normalize_timestamp(observed_at),
            ):
                transitioned_buy_symbols.append(normalized_symbol)
        events.extend(
            queue_grouped_buy_signal_events(
                transitioned_buy_symbols,
                observed_at,
                operation_key=(
                    "prediction:"
                    f"{_normalize_timestamp(observed_at).isoformat(timespec='microseconds')}"
                ),
                commit=False,
            )
        )
        if commit:
            db.session.commit()
        else:
            db.session.flush()
    except Exception:
        if commit:
            db.session.rollback()
        raise
    return events


def queue_stock_removed_events_and_delete_rules(
    symbol: object,
    *,
    operation_key: str | None = None,
    removed_at: datetime | None = None,
    commit: bool = True,
) -> list[NotificationEvent]:
    """Notify affected owners and delete every active rule for a site removal.

    Call this after setting ``ManagedSymbol.is_active`` but before committing so
    deactivation, event creation, and rule deletion share one transaction.
    """

    normalized_symbol = _normalize_symbol(symbol)
    moment = _normalize_timestamp(removed_at)
    operation_digest = hashlib.sha256(
        str(operation_key or moment.isoformat(timespec="microseconds")).encode("utf-8")
    ).hexdigest()
    rules = (
        StockNotification.query.filter_by(stock_symbol=normalized_symbol)
        .order_by(StockNotification.id.asc())
        .with_for_update()
        .all()
    )
    grouped: dict[int, list[StockNotification]] = defaultdict(list)
    for rule in rules:
        grouped[rule.user_id].append(rule)

    events: list[NotificationEvent] = []
    for user_id, owned_rules in grouped.items():
        user = db.session.get(User, user_id)
        if user is None:
            continue
        channels = {rule.delivery_channel for rule in owned_rules}
        if WEB_PUSH_CHANNEL in channels and not user_has_active_push_subscription(user_id):
            channels.discard(WEB_PUSH_CHANNEL)
            channels.add(EMAIL_CHANNEL)
        directions = [CONDITION_LABELS[rule.condition_type] for rule in owned_rules]
        event, created = _create_event(
            user=user,
            event_type=STOCK_REMOVED_EVENT,
            idempotency_key=(
                f"removed:{normalized_symbol}:{user_id}:{operation_digest}"
            ),
            title=f"ההתראה עבור {normalized_symbol} נמחקה",
            body=(
                f"המניה {normalized_symbol} הוסרה מהאתר, ולכן "
                f"{len(owned_rules)} ההתראות שהגדרת עבורה נמחקו."
            ),
            target_url="/stocks",
            channels=channels,
            stock_symbol=normalized_symbol,
            source_type="managed_symbol",
            source_id=normalized_symbol,
            payload={
                "deleted_rule_count": len(owned_rules),
                "directions": directions,
                "removed_at": moment.isoformat(),
            },
            fallback_email_when_push_unavailable=True,
        )
        if created:
            events.append(event)

    for rule in rules:
        db.session.delete(rule)
    signal_state = db.session.get(StockSignalState, normalized_symbol)
    if signal_state is not None:
        db.session.delete(signal_state)
    if commit:
        db.session.commit()
    else:
        db.session.flush()
    return events
