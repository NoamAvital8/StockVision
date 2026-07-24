import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage

from flask import current_app


DEFAULT_REPORT_EMAIL = "stockspredictions8@gmail.com"


class ReportConfigurationError(Exception):
    pass


class ReportDeliveryError(Exception):
    pass


def send_bug_report(user, description, page_url, user_agent):
    recipient = os.environ.get("BUG_REPORT_EMAIL_TO", DEFAULT_REPORT_EMAIL)
    username = os.environ.get("BUG_REPORT_SMTP_USERNAME", recipient)
    password = os.environ.get("BUG_REPORT_SMTP_PASSWORD")
    sender = os.environ.get("BUG_REPORT_FROM_EMAIL", username)
    host = os.environ.get("BUG_REPORT_SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("BUG_REPORT_SMTP_PORT", "587"))

    if not username or not password or not recipient:
        raise ReportConfigurationError("Bug report email settings are incomplete.")

    message = EmailMessage()
    message["Subject"] = f"StockVision bug report from {user.username}"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        "\n".join(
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
    )

    try:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            smtp.login(username, password)
            smtp.send_message(message)
    except Exception as exc:
        current_app.logger.exception("Bug report email delivery failed")
        raise ReportDeliveryError("Could not send bug report email.") from exc
