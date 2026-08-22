"""Bug-report email delivery and administrator resolution workflow."""

from __future__ import annotations

from datetime import datetime, timezone

from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from .. import db
from ..models import BugReport, NotificationEvent, User, utc_now
from . import email_service, notification_service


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
            f"Submitted: {datetime.now(timezone.utc).isoformat()}",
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


def mark_bug_report_fixed(report_id: int) -> tuple[BugReport, NotificationEvent]:
    """Close one open report and queue its owner's durable notification.

    Resolution state and the notification outbox entry commit in one database
    transaction. Delivery selects Web Push when the user has an active
    subscription and otherwise uses email, matching forum/system notification
    behavior.

    :param report_id: Internal report identifier selected by an administrator.
    :return: The fixed report and queued user notification event.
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
    try:
        channel = (
            notification_service.WEB_PUSH_CHANNEL
            if notification_service.user_has_active_push_subscription(report.user_id)
            else notification_service.EMAIL_CHANNEL
        )
        event = notification_service.queue_notification_event(
            user_id=report.user_id,
            event_type=notification_service.BUG_REPORT_FIXED_EVENT,
            idempotency_key=f"bug-report-fixed:{report.id}",
            title="הפנייה שלך טופלה",
            body="הפנייה ששלחת לצוות StockVision סומנה כטופלה.",
            target_url="/notifications",
            channels=(channel,),
            source_type="bug_report",
            source_id=str(report.id),
            payload={
                "bug_report_id": report.id,
                "closed_at": closed_at.isoformat(),
            },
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
