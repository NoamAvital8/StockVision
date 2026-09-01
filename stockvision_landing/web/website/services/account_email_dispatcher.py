"""Event-driven in-process dispatch for account verification and recovery email."""

from __future__ import annotations

import atexit
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Lock, Thread

from flask import Flask
from sqlalchemy.exc import SQLAlchemyError

from .. import db
from ..models import AccountToken, User
from . import account_service, email_service


DEFAULT_QUEUE_CAPACITY = 256
MAX_QUEUED_EMAIL_LENGTH = 255
_STOP_REQUEST = object()


@dataclass(frozen=True, slots=True)
class AccountEmailHealth:
    """Describe whether required account-email delivery can accept work."""

    ready: bool
    health: str


def classify_account_email_health(
    required: bool,
    configured: bool,
    worker_alive: bool,
) -> AccountEmailHealth:
    """Classify account-email readiness from policy and local worker state.

    Args:
        required: Whether verified-email registration is required in this mode.
        configured: Whether secure SMTP settings pass local validation.
        worker_alive: Whether the event-driven dispatcher thread is running.

    Returns:
        Optional readiness when verification is disabled, healthy readiness
        when every required dependency is available, or an unhealthy result.
    """
    if not required:
        return AccountEmailHealth(ready=True, health="optional")
    if configured and worker_alive:
        return AccountEmailHealth(ready=True, health="healthy")
    return AccountEmailHealth(ready=False, health="unhealthy")


@dataclass(frozen=True, slots=True)
class AccountEmailRequest:
    """Describe one account-email request without containing a raw token.

    Args:
        email: Normalized candidate account email address.
        purpose: Verification or password-reset token purpose.

    Returns:
        Immutable queue value containing only lookup information.
    """

    email: str
    purpose: str


class AccountEmailDispatcher:
    """Process account-email requests from a bounded, blocking in-process queue."""

    def __init__(
        self,
        app: Flask,
        capacity: int = DEFAULT_QUEUE_CAPACITY,
    ) -> None:
        """Create a dispatcher owned by one Flask application.

        Args:
            app: Flask application used for database and email operations.
            capacity: Maximum number of pending account-email requests.

        Returns:
            None. The worker is not started automatically.

        Raises:
            TypeError: If capacity is not an integer.
            ValueError: If capacity is not positive.
        """
        if isinstance(capacity, bool) or not isinstance(capacity, int):
            raise TypeError("Account email queue capacity must be an integer.")
        if capacity <= 0:
            raise ValueError("Account email queue capacity must be positive.")

        self._app = app
        self._queue: Queue[AccountEmailRequest | object] = Queue(maxsize=capacity)
        self._lifecycle_lock = Lock()
        self._thread: Thread | None = None
        self._accepting = True
        self._stop_enqueued = False
        self._cleanup_registered = False
        self._database_outage_logged = False

    @property
    def pending_count(self) -> int:
        """Return the approximate number of currently queued requests.

        Args:
            None.

        Returns:
            Number of queued requests, including a pending stop marker if present.
        """
        return self._queue.qsize()

    @property
    def is_running(self) -> bool:
        """Return whether the background worker thread is alive.

        Args:
            None.

        Returns:
            True only while the production worker thread is running.
        """
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def enqueue(self, email: str, purpose: str) -> bool:
        """Queue normalized lookup data without creating or storing a raw token.

        Args:
            email: Candidate account email supplied by an authentication route.
            purpose: Verification or password-reset token purpose.

        Returns:
            True when the bounded queue accepted the request, otherwise False.

        Raises:
            TypeError: If email is not text.
            ValueError: If purpose is unsupported.
        """
        if not isinstance(email, str):
            raise TypeError("Account email must be text.")
        if purpose not in account_service.ACCOUNT_TOKEN_PURPOSES:
            raise ValueError("Unsupported account token purpose.")

        normalized_email = email.strip().lower()
        if len(normalized_email) > MAX_QUEUED_EMAIL_LENGTH:
            normalized_email = ""
        request_item = AccountEmailRequest(normalized_email, purpose)

        with self._lifecycle_lock:
            if not self._accepting:
                return False
            try:
                self._queue.put_nowait(request_item)
            except Full:
                self._app.logger.warning(
                    "Account email request was dropped because the queue is full."
                )
                return False
        return True

    def run_one(self) -> bool:
        """Process one queued request synchronously for deterministic tests.

        Args:
            None.

        Returns:
            True when one account request was processed, otherwise False.

        Raises:
            Exception: Propagates unexpected worker failures to the calling test.
        """
        try:
            item = self._queue.get_nowait()
        except Empty:
            return False

        try:
            if item is _STOP_REQUEST:
                return False
            if not isinstance(item, AccountEmailRequest):  # pragma: no cover
                raise TypeError("Account email queue contained an invalid item.")
            self._process_request(item)
            return True
        finally:
            self._queue.task_done()

    def drain(self, max_items: int | None = None) -> int:
        """Synchronously process queued requests until empty or limited.

        Args:
            max_items: Optional positive maximum number of requests to process.

        Returns:
            Number of account requests processed by this call.

        Raises:
            ValueError: If max_items is supplied but is not positive.
            Exception: Propagates unexpected worker failures to the calling test.
        """
        if max_items is not None and max_items <= 0:
            raise ValueError("max_items must be positive when supplied.")

        processed = 0
        while max_items is None or processed < max_items:
            if not self.run_one():
                break
            processed += 1
        return processed

    def start(self) -> bool:
        """Start one daemon worker outside the isolated test environment.

        Args:
            None.

        Returns:
            True when a worker was started, otherwise False.
        """
        with self._lifecycle_lock:
            if self._app.testing or not self._accepting or self.is_running:
                return False
            self._thread = Thread(
                target=self._worker_loop,
                name="stockvision-account-email",
                daemon=True,
            )
            self._thread.start()
            if not self._cleanup_registered:
                atexit.register(self.stop)
                self._cleanup_registered = True
            return True

    def stop(self, timeout_seconds: float = 5.0) -> bool:
        """Stop accepting work and request a clean worker shutdown.

        Args:
            timeout_seconds: Maximum seconds to wait for the worker to finish.

        Returns:
            True when no worker remains alive, otherwise False.

        Raises:
            ValueError: If timeout_seconds is negative.
        """
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds cannot be negative.")

        with self._lifecycle_lock:
            self._accepting = False
            thread = self._thread
            if thread is None:
                return True
            if not self._stop_enqueued:
                try:
                    self._queue.put(_STOP_REQUEST, timeout=timeout_seconds)
                except Full:
                    return False
                self._stop_enqueued = True

        thread.join(timeout=timeout_seconds)
        return not thread.is_alive()

    def _worker_loop(self) -> None:
        """Block on queue events and isolate failures to their individual job.

        Args:
            None.

        Returns:
            None after the stop marker is received.
        """
        while True:
            item = self._queue.get()
            try:
                if item is _STOP_REQUEST:
                    return
                if not isinstance(item, AccountEmailRequest):  # pragma: no cover
                    raise TypeError("Account email queue contained an invalid item.")
                try:
                    self._process_request(item)
                except SQLAlchemyError as exc:
                    with self._app.app_context():
                        db.session.rollback()
                    if not self._database_outage_logged:
                        self._app.logger.warning(
                            "Account email worker paused while the database "
                            "is unavailable: %s",
                            exc.__class__.__name__,
                        )
                        self._database_outage_logged = True
                except Exception:
                    self._app.logger.exception(
                        "Unexpected account email worker failure."
                    )
                else:
                    if self._database_outage_logged:
                        self._app.logger.info(
                            "Account email worker resumed after database recovery."
                        )
                        self._database_outage_logged = False
            finally:
                self._queue.task_done()

    def _process_request(self, request_item: AccountEmailRequest) -> None:
        """Resolve one account, create a hashed token, and attempt delivery.

        Args:
            request_item: Normalized email and token purpose from the queue.

        Returns:
            None. Unknown requests remain silent; ineligible and throttled
            requests are logged without account identifiers.

        Raises:
            Exception: Unexpected database or programming failures are propagated.
        """
        with self._app.app_context():
            user = User.query.filter_by(email=request_item.email).first()
            if user is None:
                return
            if (
                request_item.purpose == account_service.VERIFY_EMAIL_PURPOSE
                and user.email_verified_at is not None
            ):
                self._app.logger.info(
                    "Verification email request was ignored because the account "
                    "is already verified."
                )
                return

            issued = account_service.issue_account_token(
                user,
                request_item.purpose,
            )
            if issued is None:
                self._app.logger.info(
                    "Account email request was suppressed by the per-account "
                    "cooldown for purpose %s.",
                    request_item.purpose,
                )
                db.session.rollback()
                return

            token_record, raw_token = issued
            user_id = user.id
            issued_at = token_record.created_at
            db.session.commit()
            token_id = token_record.id
            sender = (
                account_service.send_verification_email
                if request_item.purpose == account_service.VERIFY_EMAIL_PURPOSE
                else account_service.send_password_reset_email
            )
            try:
                sender(user, raw_token)
            except (
                email_service.EmailConfigurationError,
                email_service.EmailDeliveryError,
            ) as exc:
                self._app.logger.warning(
                    "Account email was not delivered: %s",
                    exc,
                )
                db.session.rollback()
                persisted_token = db.session.get(AccountToken, token_id)
                if persisted_token is not None:
                    db.session.delete(persisted_token)
                account_service.release_account_email_slot(
                    user_id,
                    request_item.purpose,
                    issued_at,
                )
                db.session.commit()
            else:
                self._app.logger.info(
                    "Account email was accepted by SMTP for purpose %s.",
                    request_item.purpose,
                )
