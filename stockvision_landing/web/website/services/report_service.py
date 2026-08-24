"""Bug-report email delivery and administrator resolution workflow."""

from __future__ import annotations

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from .. import db
from ..models import BugReport, NotificationEvent, User, utc_now
from . import email_service, notification_service, time_service


MAX_RESOLUTION_NOTE_LENGTH = 1000


class ReportConfigurationError(RuntimeError):
    """Raised when bug-report email cannot use the shared SMTP account."""


class ReportDeliveryError(RuntimeError):
    """Raised when the configured SMTP provider rejects a bug-report email."""


class ReportNotFoundError(LookupError):
    """Raised when an administrator targets a missing bug-report record."""


class ReportAlreadyFixedError(RuntimeError):
    """Raised when an administrator repeats an already completed closure."""


class ReportPersistenceError(RuntimeError):
    """Raised when report resolution and its notification cannot commit."""


class ReportValidationError(ValueError):
    """Raised when administrator-supplied resolution data is invalid."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        """Store a controlled message and its matching HTTP status.

        :param message: Safe validation detail suitable for an error response.
        :param status_code: Defined HTTP status returned by the admin route.
        :return: Nothing after initializing the exception.
        """
        super().__init__(message)
        self.status_code = status_code


def delete_user_bug_report(user_id: int, report_id: int) -> None:
    """Permanently delete one support request owned by a specific user.

    Both identifiers are validated before the ownership-filtered query. A
    missing report and a report belonging to another account deliberately
    produce the same not-found error to avoid leaking record existence.

    :param user_id: Authenticated owner's positive database identifier.
    :param report_id: Positive identifier of the report selected for deletion.
    :return: Nothing after the deletion commits successfully.
    :raises ReportNotFoundError: If either identifier is invalid or the owned
        report does not exist.
    :raises ReportPersistenceError: If the database cannot load or commit the
        deletion.
    """
    if (
        isinstance(user_id, bool)
        or not isinstance(user_id, int)
        or user_id <= 0
        or isinstance(report_id, bool)
        or not isinstance(report_id, int)
        or report_id <= 0
    ):
        raise ReportNotFoundError("הפנייה לא נמצאה.")
    try:
        report = BugReport.query.filter_by(
            id=report_id,
            user_id=user_id,
        ).with_for_update().first()
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ReportPersistenceError("לא ניתן לטעון את הפנייה.") from exc
    if report is None:
        raise ReportNotFoundError("הפנייה לא נמצאה.")
    try:
        db.session.delete(report)
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.exception("Bug-report deletion could not be persisted.")
        raise ReportPersistenceError("לא ניתן למחוק את הפנייה כרגע.") from exc


def send_bug_report(
    user: User,
    description: str,
    page_url: str,
    user_agent: str,
) -> None:
    """Email one authenticated report through the site's shared SMTP account.

    The body is always built as plain text, so report content is data rather
    than executable HTML or code. ``BUG_REPORT_EMAIL_TO`` may override the
    destination; otherwise the configured ``SMTP_USERNAME`` inbox is used.

    :param user: Authenticated account that submitted the report.
    :param description: Validated report text written by the user.
    :param page_url: Page from which the report form was submitted.
    :param user_agent: Capped browser identification string for diagnosis.
    :return: Nothing after the SMTP provider accepts the email.
    :raises ReportConfigurationError: If recipient or shared SMTP settings are
        incomplete.
    :raises ReportDeliveryError: If the configured SMTP provider cannot send.
    """
    if not isinstance(description, str) or not description:
        raise ReportConfigurationError("Bug-report text must be plain text.")
    if not isinstance(page_url, str) or not isinstance(user_agent, str):
        raise ReportConfigurationError("Bug-report metadata must be text.")

    recipient_value = current_app.config.get("BUG_REPORT_EMAIL_TO", "")
    recipient = recipient_value.strip() if isinstance(recipient_value, str) else ""
    if not recipient:
        raise ReportConfigurationError("Bug-report recipient is not configured.")

    subject = f"StockVision bug report from {user.username}"
    body = "\n".join(
        [
            "New StockVision bug report",
            "",
            f"User: {user.username}",
            f"Email: {user.email}",
            f"Page: {page_url or 'Unknown'}",
            "Submitted (Israel time): "
            f"{time_service.format_israel_datetime(utc_now(), '%Y-%m-%d %H:%M:%S %Z')}",
            f"User agent: {user_agent or 'Unknown'}",
            "",
            "Report:",
            description,
        ]
    )
    try:
        email_service.send_email(recipient, subject, body)
    except email_service.EmailConfigurationError as exc:
        raise ReportConfigurationError(
            "Bug-report email settings are incomplete."
        ) from exc
    except email_service.EmailDeliveryError as exc:
        raise ReportDeliveryError("Could not send bug-report email.") from exc


def normalize_resolution_note(value: object | None) -> str | None:
    """Validate and normalize an optional administrator resolution note.

    The value is type-checked before any string operation. Blank text becomes
    ``None`` so unresolved and note-free records retain a compact database
    representation; non-empty notes remain plain text for escaped rendering.

    :param value: Submitted form value, an empty value, or ``None``.
    :return: Trimmed plain text, or ``None`` when no note was supplied.
    :raises ReportValidationError: For non-text or oversized note values.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ReportValidationError("The resolution note must be plain text.")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > MAX_RESOLUTION_NOTE_LENGTH:
        raise ReportValidationError(
            f"The resolution note exceeds {MAX_RESOLUTION_NOTE_LENGTH} characters.",
            status_code=413,
        )
    return normalized


def mark_bug_report_fixed(
    report_id: int,
    resolution_note: object | None = None,
) -> tuple[BugReport, NotificationEvent | None]:
    """Close one open report and queue its owner's durable notification.

    Resolution state and, for an existing account, the notification outbox
    entry commit in one database transaction. A retained report whose owner
    deleted their account is still closed successfully without attempting an
    impossible notification.

    :param report_id: Internal report identifier selected by an administrator.
    :param resolution_note: Optional plain-text answer shown to the reporter.
    :return: The fixed report and queued notification event, or ``None`` when
        the reporting account was deleted.
    :raises ReportNotFoundError: If no report has the supplied identifier.
    :raises ReportAlreadyFixedError: If the report was previously closed.
    :raises ReportPersistenceError: If resolution and notification cannot be
        stored atomically.
    """
    if (
        isinstance(report_id, bool)
        or not isinstance(report_id, int)
        or report_id <= 0
    ):
        raise ReportNotFoundError("The bug report was not found.")
    normalized_note = normalize_resolution_note(resolution_note)

    try:
        report = BugReport.query.filter_by(id=report_id).with_for_update().first()
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ReportPersistenceError(
            "The bug report could not be loaded."
        ) from exc
    if report is None:
        raise ReportNotFoundError("The bug report was not found.")
    if report.fixed is not None:
        raise ReportAlreadyFixedError("The bug report is already marked as fixed.")

    closed_at = utc_now()
    report.fixed = True
    report.closed_at = closed_at
    report.resolution_note = normalized_note
    try:
        event = None
        if report.user_id is not None:
            channel = (
                notification_service.WEB_PUSH_CHANNEL
                if notification_service.user_has_active_push_subscription(
                    report.user_id
                )
                else notification_service.EMAIL_CHANNEL
            )
            notification_body = "הפנייה ששלחת לצוות StockVision סומנה כטופלה."
            if normalized_note is not None:
                notification_body += f"\nהערת הצוות: {normalized_note}"
            payload: dict[str, object] = {
                "bug_report_id": report.id,
                "closed_at": closed_at.isoformat(),
            }
            if normalized_note is not None:
                payload["resolution_note"] = normalized_note
            event = notification_service.queue_notification_event(
                user_id=report.user_id,
                event_type=notification_service.BUG_REPORT_FIXED_EVENT,
                idempotency_key=f"bug-report-fixed:{report.id}",
                title="הפנייה שלך טופלה",
                body=notification_body,
                target_url="/notifications",
                channels=(channel,),
                source_type="bug_report",
                source_id=str(report.id),
                payload=payload,
                fallback_email_when_push_unavailable=True,
                commit=False,
            )
        db.session.commit()
    except (SQLAlchemyError, notification_service.NotificationDomainError) as exc:
        db.session.rollback()
        current_app.logger.exception("Bug-report resolution could not be persisted.")
        raise ReportPersistenceError(
            "The bug report could not be marked as fixed."
        ) from exc
    return report, event
