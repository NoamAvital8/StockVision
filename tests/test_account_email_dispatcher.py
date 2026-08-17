"""Focused tests for event-driven account-email dispatch."""

from __future__ import annotations

from dataclasses import fields
from datetime import datetime
from pathlib import Path
from threading import Barrier, Lock, Thread

import pytest
from flask import Flask
from flask.testing import FlaskClient

from website import create_app, db
from website.models import AccountEmailThrottle, AccountToken, User
from website.services import account_service
from website.services.account_email_dispatcher import (
    AccountEmailDispatcher,
    AccountEmailRequest,
)

from .helpers import create_user, email_for


def dispatcher_for(app: Flask) -> AccountEmailDispatcher:
    """Return the account-email dispatcher installed on a test application.

    Args:
        app: Isolated Flask application created for a test.

    Returns:
        The app-owned dispatcher configured without a background test thread.

    Raises:
        AssertionError: If dispatcher wiring is absent or has the wrong type.
    """
    dispatcher = app.extensions.get("account_email_dispatcher")
    assert isinstance(dispatcher, AccountEmailDispatcher)
    return dispatcher


def test_generic_routes_publish_every_request_before_delivery(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Publish known and unknown candidates without synchronous SMTP work.

    Args:
        app: Isolated Flask application containing one verified account.
        client: Flask test client used to submit generic email forms.
        monkeypatch: Pytest helper used to replace real email delivery.

    Returns:
        None. Assertions verify response equality, queueing, and deferred delivery.
    """
    create_user(app, "Alice")
    delivered: list[str] = []
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda user, raw_token: delivered.append(raw_token),
    )
    dispatcher = dispatcher_for(app)

    known_forgot = client.post(
        "/forgot-password",
        data={"email": "  ALICE@EXAMPLE.COM  "},
    )
    unknown_forgot = client.post(
        "/forgot-password",
        data={"email": "missing@example.com"},
    )
    known_resend = client.post(
        "/resend-verification",
        data={"email": email_for("Alice")},
    )
    unknown_resend = client.post(
        "/resend-verification",
        data={"email": "not-an-email"},
    )

    assert known_forgot.status_code == unknown_forgot.status_code == 200
    assert known_forgot.get_data() == unknown_forgot.get_data()
    assert known_resend.status_code == unknown_resend.status_code == 200
    assert known_resend.get_data() == unknown_resend.get_data()
    assert delivered == []
    assert dispatcher.pending_count == 4
    with app.app_context():
        assert AccountToken.query.count() == 0
        assert AccountEmailThrottle.query.count() == 0

    assert dispatcher.drain() == 4
    assert len(delivered) == 1


def test_queue_item_is_normalized_and_contains_no_raw_token(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep only normalized lookup data in each pending queue event.

    Args:
        app: Isolated Flask application that owns the dispatcher.
        monkeypatch: Pytest helper used to observe deterministic processing.

    Returns:
        None. Assertions inspect the event fields and normalized value.
    """
    dispatcher = dispatcher_for(app)
    observed: list[AccountEmailRequest] = []
    monkeypatch.setattr(dispatcher, "_process_request", observed.append)

    assert dispatcher.enqueue(
        "  ALICE@Example.COM  ",
        account_service.RESET_PASSWORD_PURPOSE,
    )
    assert dispatcher.run_one() is True

    assert [field.name for field in fields(AccountEmailRequest)] == [
        "email",
        "purpose",
    ]
    assert observed == [
        AccountEmailRequest(
            "alice@example.com",
            account_service.RESET_PASSWORD_PURPOSE,
        )
    ]


def test_bounded_queue_and_manual_test_lifecycle(app: Flask) -> None:
    """Reject overflow and keep test dispatchers free of background threads.

    Args:
        app: Isolated Flask application used by a capacity-one dispatcher.

    Returns:
        None. Assertions verify bounded publication and deterministic shutdown.
    """
    dispatcher = AccountEmailDispatcher(app, capacity=1)

    assert dispatcher.start() is False
    assert dispatcher.is_running is False
    assert dispatcher.enqueue(
        "one@example.com",
        account_service.RESET_PASSWORD_PURPOSE,
    )
    assert not dispatcher.enqueue(
        "two@example.com",
        account_service.RESET_PASSWORD_PURPOSE,
    )
    assert dispatcher.stop() is True
    assert not dispatcher.enqueue(
        "three@example.com",
        account_service.RESET_PASSWORD_PURPOSE,
    )


def test_production_worker_blocks_and_stops_cleanly(app: Flask) -> None:
    """Start and stop the daemon worker without publishing a database job.

    Args:
        app: Isolated Flask application temporarily switched out of test mode.

    Returns:
        None. Assertions verify explicit production lifecycle controls.
    """
    dispatcher = AccountEmailDispatcher(app, capacity=1)
    original_testing = app.config["TESTING"]
    app.config["TESTING"] = False
    try:
        assert dispatcher.start() is True
        assert dispatcher.is_running is True
        assert dispatcher.stop(timeout_seconds=2) is True
        assert dispatcher.is_running is False
    finally:
        app.config["TESTING"] = original_testing


def test_two_dispatchers_atomically_share_one_email_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Allow exactly one token when two worker threads race for one account.

    Args:
        tmp_path: Isolated directory containing a file-backed SQLite database.
        monkeypatch: Pytest helper used to synchronize and capture both workers.

    Returns:
        None. Assertions verify one throttle, token, and delivered raw value.
    """
    database_path = tmp_path / "account-email-race.db"
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
        }
    )
    create_user(application, "Alice")
    first = AccountEmailDispatcher(application, capacity=1)
    second = AccountEmailDispatcher(application, capacity=1)
    assert first.enqueue(
        email_for("Alice"),
        account_service.RESET_PASSWORD_PURPOSE,
    )
    assert second.enqueue(
        email_for("Alice"),
        account_service.RESET_PASSWORD_PURPOSE,
    )

    barrier = Barrier(2)
    original_acquire = account_service.acquire_account_email_slot
    delivered: list[str] = []
    delivery_lock = Lock()
    errors: list[BaseException] = []

    def synchronized_acquire(
        user_id: int,
        purpose: str,
        now: datetime | None = None,
    ) -> bool:
        """Release both worker threads into the atomic reservation together.

        Args:
            user_id: Account competing for the shared throttle row.
            purpose: Password-reset purpose used by both dispatchers.
            now: Optional timestamp forwarded to the production helper.

        Returns:
            Result of the original atomic slot reservation.
        """
        barrier.wait(timeout=10)
        return original_acquire(user_id, purpose, now)

    def capture_delivery(user: User, raw_token: str) -> None:
        """Record one delivered raw token without opening an SMTP connection.

        Args:
            user: Account selected by the dispatcher.
            raw_token: Ephemeral token generated inside the winning worker.

        Returns:
            None. The token is retained only by this isolated test.
        """
        del user
        with delivery_lock:
            delivered.append(raw_token)

    def run_dispatcher(dispatcher: AccountEmailDispatcher) -> None:
        """Run one dispatcher and capture unexpected concurrent failures.

        Args:
            dispatcher: One independently queued manual dispatcher.

        Returns:
            None. Any failure is appended for the main test thread.
        """
        try:
            assert dispatcher.run_one() is True
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    monkeypatch.setattr(
        account_service,
        "acquire_account_email_slot",
        synchronized_acquire,
    )
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        capture_delivery,
    )
    threads = [
        Thread(target=run_dispatcher, args=(dispatcher,))
        for dispatcher in (first, second)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
    assert len(delivered) == 1
    with application.app_context():
        assert AccountEmailThrottle.query.count() == 1
        assert AccountToken.query.count() == 1
        token_record = AccountToken.query.one()
        assert token_record.token_digest == account_service.hash_account_token(
            delivered[0]
        )
        db.engine.dispose()
