"""Focused delivery and retry tests for the durable notification outbox."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.exc import SQLAlchemyError

from website import db
from website.models import NotificationDelivery, PushSubscription, utc_now
from website.services import notification_service
from website.services.notification_dispatcher import (
    NotificationDispatcher,
    PermanentDeliveryError,
)

from .helpers import create_user


def test_dispatcher_delivers_email_and_marks_outbox_complete(app, monkeypatch) -> None:
    user = create_user(app, "DispatchEmail")
    observed: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        "website.services.notification_dispatcher.email_service.send_email",
        lambda recipient, subject, body: observed.append((recipient, subject, body)),
    )
    with app.app_context():
        notification_service.queue_notification_event(
            user_id=user.id,
            event_type="test_event",
            idempotency_key="dispatch-email-one",
            title="Test title",
            body="Test body",
            target_url="/",
            channels=("email",),
        )

    dispatcher = NotificationDispatcher(app)
    assert dispatcher.run_one()
    assert observed == [("dispatchemail@example.com", "Test title", "Test body")]
    with app.app_context():
        delivery = NotificationDelivery.query.one()
        assert delivery.status == "delivered"
        assert delivery.attempt_count == 1
        assert delivery.delivered_at is not None


def test_dispatcher_retries_transient_failure_then_succeeds(app, monkeypatch) -> None:
    user = create_user(app, "DispatchRetry")
    attempts = 0

    def flaky_send(recipient: str, subject: str, body: str) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary SMTP outage")

    monkeypatch.setattr(
        "website.services.notification_dispatcher.email_service.send_email",
        flaky_send,
    )
    with app.app_context():
        notification_service.queue_notification_event(
            user_id=user.id,
            event_type="test_event",
            idempotency_key="dispatch-email-retry",
            title="Retry title",
            body="Retry body",
            target_url="/",
            channels=("email",),
        )

    dispatcher = NotificationDispatcher(app, max_attempts=3)
    assert dispatcher.run_one()
    with app.app_context():
        delivery = NotificationDelivery.query.one()
        assert delivery.status == "retry"
        delivery.next_attempt_at = utc_now() - timedelta(seconds=1)
        db.session.commit()
    assert dispatcher.run_one()
    with app.app_context():
        delivery = NotificationDelivery.query.one()
        assert delivery.status == "delivered"
        assert delivery.attempt_count == 2


def test_permanent_push_failure_revokes_subscription(app) -> None:
    user = create_user(app, "ExpiredPush")
    with app.app_context():
        notification_service.register_push_subscription(
            user.id,
            "https://push.example.test/expired",
            "p" * 64,
            "a" * 24,
        )
        notification_service.queue_notification_event(
            user_id=user.id,
            event_type="test_event",
            idempotency_key="dispatch-push-expired",
            title="Push title",
            body="Push body",
            target_url="/",
            channels=("web_push",),
        )

    def expired_sender(destination, payload) -> None:
        raise PermanentDeliveryError("subscription expired")

    dispatcher = NotificationDispatcher(app, push_sender=expired_sender)
    assert dispatcher.run_one()
    with app.app_context():
        delivery = NotificationDelivery.query.one()
        subscription = PushSubscription.query.one()
        assert delivery.status == "permanent_failure"
        assert subscription.revoked_at is not None


def test_stale_processing_claim_is_recovered(app, monkeypatch) -> None:
    user = create_user(app, "StaleClaim")
    monkeypatch.setattr(
        "website.services.notification_dispatcher.email_service.send_email",
        lambda recipient, subject, body: None,
    )
    with app.app_context():
        notification_service.queue_notification_event(
            user_id=user.id,
            event_type="test_event",
            idempotency_key="dispatch-stale-claim",
            title="Stale title",
            body="Stale body",
            target_url="/",
            channels=("email",),
        )
        delivery = NotificationDelivery.query.one()
        delivery.status = "processing"
        delivery.claimed_at = utc_now() - timedelta(minutes=10)
        db.session.commit()

    dispatcher = NotificationDispatcher(app, visibility_timeout_seconds=30)
    assert dispatcher.run_one()
    with app.app_context():
        assert NotificationDelivery.query.one().status == "delivered"


def test_dispatcher_logs_database_outage_once_and_recovery(app, caplog, monkeypatch) -> None:
    """Expected DB outages avoid repeated tracebacks and announce recovery."""
    dispatcher = NotificationDispatcher(app, poll_seconds=0.01)
    attempts = 0

    def run_one() -> bool:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise SQLAlchemyError("database down")
        dispatcher._stop_event.set()
        return False

    monkeypatch.setattr(dispatcher, "run_one", run_one)

    with caplog.at_level("INFO"):
        dispatcher._worker_loop()

    messages = [record.getMessage() for record in caplog.records]
    assert sum("Notification dispatcher paused" in message for message in messages) == 1
    assert any("Notification dispatcher resumed" in message for message in messages)
    assert not any("Unexpected notification dispatcher failure" in message for message in messages)
