"""Crash-recoverable database outbox dispatcher for email and Web Push."""

from __future__ import annotations

import atexit
import json
from collections.abc import Callable
from datetime import timedelta
from threading import Event, Lock, Thread
from typing import Any

from flask import Flask
from sqlalchemy import and_, or_
from sqlalchemy.exc import SQLAlchemyError

from .. import db
from ..models import NotificationDelivery, PushSubscription, utc_now
from . import email_service


PushSender = Callable[[dict[str, object], dict[str, object]], None]


class PermanentDeliveryError(RuntimeError):
    """Mark a destination unusable without retrying the same outbox row."""


class NotificationDispatcher:
    """Claim and deliver durable outbox rows with bounded retry backoff."""

    def __init__(
        self,
        app: Flask,
        *,
        push_sender: PushSender | None = None,
        max_attempts: int = 6,
        poll_seconds: float = 2.0,
        visibility_timeout_seconds: float = 120.0,
    ) -> None:
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        if poll_seconds <= 0 or visibility_timeout_seconds <= 0:
            raise ValueError("dispatcher timing values must be positive")
        self._app = app
        self._push_sender = push_sender or self._send_web_push
        self._max_attempts = max_attempts
        self._poll_seconds = poll_seconds
        self._visibility_timeout = timedelta(seconds=visibility_timeout_seconds)
        self._stop_event = Event()
        self._lifecycle_lock = Lock()
        self._thread: Thread | None = None
        self._cleanup_registered = False
        self._database_outage_logged = False

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> bool:
        """Start one polling thread outside the isolated test environment."""

        with self._lifecycle_lock:
            if self._app.testing or self.is_running:
                return False
            self._stop_event.clear()
            self._thread = Thread(
                target=self._worker_loop,
                name="stockvision-notification-outbox",
                daemon=True,
            )
            self._thread.start()
            if not self._cleanup_registered:
                atexit.register(self.stop)
                self._cleanup_registered = True
            return True

    def stop(self, timeout_seconds: float = 5.0) -> bool:
        """Request dispatcher shutdown and wait briefly for the worker."""

        if timeout_seconds < 0:
            raise ValueError("timeout_seconds cannot be negative")
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout_seconds)
        return not thread.is_alive()

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                processed = self.run_one()
            except SQLAlchemyError as exc:
                with self._app.app_context():
                    db.session.rollback()
                if not self._database_outage_logged:
                    self._app.logger.warning(
                        "Notification dispatcher paused while the database "
                        "is unavailable: %s",
                        exc.__class__.__name__,
                    )
                    self._database_outage_logged = True
                processed = False
            except Exception:
                self._app.logger.exception("Unexpected notification dispatcher failure")
                processed = False
            else:
                if self._database_outage_logged:
                    self._app.logger.info(
                        "Notification dispatcher resumed after database recovery."
                    )
                    self._database_outage_logged = False
            if not processed:
                self._stop_event.wait(self._poll_seconds)

    def drain(self, max_items: int | None = None) -> int:
        """Synchronously process ready rows for deterministic tests and tools."""

        if max_items is not None and max_items <= 0:
            raise ValueError("max_items must be positive when supplied")
        processed = 0
        while max_items is None or processed < max_items:
            if not self.run_one():
                break
            processed += 1
        return processed

    def run_one(self) -> bool:
        """Claim one ready row, deliver it, and persist its resulting state."""

        with self._app.app_context():
            delivery_id = self._claim_one()
            if delivery_id is None:
                return False
            delivery = db.session.get(NotificationDelivery, delivery_id)
            if delivery is None:  # pragma: no cover - protected by foreign keys
                return True
            try:
                self._deliver(delivery)
            except PermanentDeliveryError as exc:
                self._mark_failure(
                    delivery,
                    exc,
                    permanent=True,
                    revoke_destination=True,
                )
            except Exception as exc:
                permanent = delivery.attempt_count >= self._max_attempts
                self._mark_failure(
                    delivery,
                    exc,
                    permanent=permanent,
                    revoke_destination=False,
                )
            else:
                now = utc_now()
                delivery.status = "delivered"
                delivery.delivered_at = now
                delivery.claimed_at = None
                delivery.last_error = None
                db.session.commit()
            return True

    def _claim_one(self) -> int | None:
        now = utc_now()
        stale_before = now - self._visibility_timeout
        delivery = (
            NotificationDelivery.query.filter(
                or_(
                    and_(
                        NotificationDelivery.status.in_(("pending", "retry")),
                        NotificationDelivery.next_attempt_at <= now,
                    ),
                    and_(
                        NotificationDelivery.status == "processing",
                        NotificationDelivery.claimed_at.is_not(None),
                        NotificationDelivery.claimed_at <= stale_before,
                    ),
                )
            )
            .order_by(
                NotificationDelivery.next_attempt_at.asc(),
                NotificationDelivery.id.asc(),
            )
            .with_for_update(skip_locked=True)
            .first()
        )
        if delivery is None:
            return None
        delivery.status = "processing"
        delivery.claimed_at = now
        delivery.attempt_count += 1
        delivery_id = delivery.id
        db.session.commit()
        return delivery_id

    def _deliver(self, delivery: NotificationDelivery) -> None:
        event = delivery.event
        destination = dict(delivery.destination or {})
        if delivery.channel == "email":
            recipient = destination.get("email")
            if not isinstance(recipient, str) or not recipient:
                raise PermanentDeliveryError("Email destination is missing")
            email_service.send_email(recipient, event.title, event.body)
            return
        if delivery.channel == "web_push":
            payload = {
                "title": event.title,
                "body": event.body,
                "url": event.target_url,
                "event_id": event.id,
                "event_type": event.event_type,
            }
            self._push_sender(destination, payload)
            return
        raise PermanentDeliveryError("Unsupported notification delivery channel")

    def _mark_failure(
        self,
        delivery: NotificationDelivery,
        error: Exception,
        *,
        permanent: bool,
        revoke_destination: bool,
    ) -> None:
        now = utc_now()
        message = f"{type(error).__name__}: {error}"[:1000]
        delivery.claimed_at = None
        delivery.last_error = message
        if permanent:
            delivery.status = "permanent_failure"
            if revoke_destination and delivery.push_subscription_id is not None:
                subscription = db.session.get(
                    PushSubscription,
                    delivery.push_subscription_id,
                )
                if (
                    subscription is not None
                    and subscription.user_id == delivery.event.user_id
                    and subscription.revoked_at is None
                ):
                    subscription.revoked_at = now
        else:
            delivery.status = "retry"
            delay_seconds = min(3600, 2 ** min(delivery.attempt_count, 10))
            delivery.next_attempt_at = now + timedelta(seconds=delay_seconds)
        db.session.commit()
        self._app.logger.warning(
            "Notification delivery %s failed on attempt %s: %s",
            delivery.id,
            delivery.attempt_count,
            message,
        )

    def _send_web_push(
        self,
        destination: dict[str, object],
        payload: dict[str, object],
    ) -> None:
        private_key = str(self._app.config.get("VAPID_PRIVATE_KEY", "")).strip()
        subject = str(self._app.config.get("VAPID_CLAIMS_SUBJECT", "")).strip()
        if not private_key or not subject:
            raise RuntimeError("VAPID configuration is incomplete")
        try:
            from pywebpush import WebPushException, webpush
        except ImportError as exc:  # pragma: no cover - dependency integration hook
            raise RuntimeError("pywebpush is not installed") from exc

        try:
            webpush(
                subscription_info=destination,
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=private_key,
                vapid_claims={"sub": subject},
                ttl=300,
            )
        except WebPushException as exc:
            status_code: Any = getattr(getattr(exc, "response", None), "status_code", None)
            if status_code in {404, 410}:
                raise PermanentDeliveryError("Push subscription expired") from exc
            raise
