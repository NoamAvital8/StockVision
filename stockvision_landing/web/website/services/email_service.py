"""Shared SMTP delivery for account and application email messages."""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app


class EmailConfigurationError(RuntimeError):
    """Raised when required SMTP settings are missing or malformed."""


class EmailDeliveryError(RuntimeError):
    """Raised when a configured SMTP server cannot deliver a message."""


def smtp_configuration_is_ready() -> bool:
    """Return whether account-email delivery has complete secure SMTP settings.

    Args:
        None. Settings are read from the active Flask application.

    Returns:
        True when SMTP settings pass local validation, otherwise False.
    """
    try:
        _smtp_settings()
    except EmailConfigurationError:
        return False
    return True


def send_email(recipient: str, subject: str, body: str) -> None:
    """Deliver one plain-text email through the configured SMTP account.

    Args:
        recipient: Destination email address.
        subject: Single-line email subject.
        body: Plain-text message content.

    Returns:
        None after SMTP accepts the message.

    Raises:
        EmailConfigurationError: If SMTP settings or message headers are invalid.
        EmailDeliveryError: If connection, authentication, or delivery fails.
    """
    settings = _smtp_settings()
    if not isinstance(recipient, str) or not recipient.strip():
        raise EmailConfigurationError("A recipient email address is required.")
    if not isinstance(subject, str) or not subject.strip() or "\n" in subject or "\r" in subject:
        raise EmailConfigurationError("A valid single-line email subject is required.")
    if not isinstance(body, str) or not body:
        raise EmailConfigurationError("Email body text is required.")

    message = EmailMessage()
    try:
        message["Subject"] = subject
        message["From"] = settings["sender"]
        message["To"] = recipient.strip()
        message.set_content(body)
    except (TypeError, ValueError) as exc:
        raise EmailConfigurationError("Email headers are invalid.") from exc

    try:
        with smtplib.SMTP(
            settings["host"],
            settings["port"],
            timeout=settings["timeout"],
        ) as smtp:
            if settings["starttls"]:
                smtp.starttls(context=ssl.create_default_context())
            smtp.login(settings["username"], settings["password"])
            smtp.send_message(message)
    except Exception as exc:
        current_app.logger.exception("SMTP email delivery failed")
        raise EmailDeliveryError("The email could not be delivered.") from exc


def _smtp_settings() -> dict[str, str | int | float | bool]:
    """Read and validate generic SMTP settings from Flask configuration.

    Args:
        None.

    Returns:
        Validated host, port, credentials, sender, timeout, and TLS settings.

    Raises:
        EmailConfigurationError: If a required setting is absent or malformed.
    """
    host = str(current_app.config.get("SMTP_HOST", "")).strip()
    username = str(current_app.config.get("SMTP_USERNAME", "")).strip()
    password = str(current_app.config.get("SMTP_PASSWORD", ""))
    sender = str(current_app.config.get("SMTP_FROM_EMAIL", "")).strip() or username
    if not host or not username or not password or not sender:
        raise EmailConfigurationError("SMTP email settings are incomplete.")

    try:
        port = int(current_app.config.get("SMTP_PORT", 587))
        timeout = float(current_app.config.get("SMTP_TIMEOUT_SECONDS", 20))
    except (TypeError, ValueError) as exc:
        raise EmailConfigurationError("SMTP port and timeout must be numeric.") from exc
    if not 1 <= port <= 65535 or timeout <= 0:
        raise EmailConfigurationError("SMTP port or timeout is outside its valid range.")

    starttls_value = current_app.config.get("SMTP_STARTTLS", True)
    if isinstance(starttls_value, str):
        starttls = starttls_value.strip().lower() in {"1", "true", "yes", "on"}
    else:
        starttls = bool(starttls_value)
    if not starttls and not current_app.testing:
        raise EmailConfigurationError(
            "SMTP_STARTTLS may be disabled only in isolated tests."
        )

    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "sender": sender,
        "timeout": timeout,
        "starttls": starttls,
    }
