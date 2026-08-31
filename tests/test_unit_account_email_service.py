"""Unit tests for shared account validation and SMTP delivery."""

from __future__ import annotations

import ssl
from types import SimpleNamespace

import pytest
from flask import Flask

from website.services import account_service, email_service


def configure_test_smtp(app: Flask) -> None:
    """Populate deterministic SMTP configuration on an isolated application.

    Args:
        app: Flask application whose configuration is updated in place.

    Returns:
        None. No network connection is opened.
    """
    app.config.update(
        SMTP_HOST="smtp.example.com",
        SMTP_PORT=587,
        SMTP_USERNAME="mailer@example.com",
        SMTP_PASSWORD="test-secret",
        SMTP_FROM_EMAIL="mailer@example.com",
        SMTP_STARTTLS=True,
        SMTP_TIMEOUT_SECONDS=7,
        APP_BASE_URL="https://stocks.example.test",
    )


def test_send_email_uses_tls_login_and_plain_text_message(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send through the configured SMTP flow without opening a real connection.

    Args:
        app: Isolated Flask application that owns SMTP configuration.
        monkeypatch: Pytest helper used to replace the SMTP client.

    Returns:
        None. Assertions verify TLS, authentication, and message content.
    """
    configure_test_smtp(app)
    observed: dict[str, object] = {"calls": []}

    class FakeSMTP:
        """Record the SMTP operations performed by the delivery service."""

        def __init__(self, host: str, port: int, timeout: float) -> None:
            """Capture connection settings without connecting.

            Args:
                host: Configured SMTP host.
                port: Configured SMTP port.
                timeout: Configured connection timeout.

            Returns:
                None. Values are recorded for assertions.
            """
            observed.update({"host": host, "port": port, "timeout": timeout})

        def __enter__(self) -> "FakeSMTP":
            """Return this fake SMTP context manager.

            Args:
                None.

            Returns:
                This fake SMTP instance.
            """
            return self

        def __exit__(
            self,
            exc_type: object,
            exc: object,
            traceback: object,
        ) -> bool:
            """Leave the fake SMTP context without suppressing failures.

            Args:
                exc_type: Exception class raised inside the context, if any.
                exc: Exception instance raised inside the context, if any.
                traceback: Traceback associated with the exception, if any.

            Returns:
                False so unexpected failures remain visible.
            """
            return False

        def starttls(self, *, context: ssl.SSLContext) -> None:
            """Record the TLS upgrade.

            Args:
                context: Certificate-verifying SSL context supplied by the service.

            Returns:
                None. The verified TLS context and call are recorded.
            """
            observed["calls"].append("starttls")
            observed["tls_context"] = context

        def login(self, username: str, password: str) -> None:
            """Record SMTP authentication values.

            Args:
                username: Configured SMTP username.
                password: Configured SMTP password.

            Returns:
                None. Credentials are retained only in this isolated test.
            """
            observed["calls"].append("login")
            observed.update({"username": username, "password": password})

        def send_message(self, message: object) -> None:
            """Record the generated email message.

            Args:
                message: EmailMessage produced by the delivery service.

            Returns:
                None. The message is retained for assertions.
            """
            observed["calls"].append("send_message")
            observed["message"] = message

    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)

    with app.app_context():
        email_service.send_email(
            "alice@example.com",
            "StockVision test",
            "Plain-text content",
        )

    assert observed["host"] == "smtp.example.com"
    assert observed["port"] == 587
    assert observed["timeout"] == 7
    assert observed["calls"] == ["starttls", "login", "send_message"]
    assert isinstance(observed["tls_context"], ssl.SSLContext)
    assert observed["message"]["To"] == "alice@example.com"
    assert "Plain-text content" in observed["message"].get_content()


def test_send_email_rejects_malformed_numeric_configuration(app: Flask) -> None:
    """Map an invalid SMTP port to a defined configuration error.

    Args:
        app: Isolated Flask application whose SMTP port is malformed.

    Returns:
        None. The assertion verifies no unhandled ValueError escapes.
    """
    configure_test_smtp(app)
    app.config["SMTP_PORT"] = "not-a-port"

    with app.app_context(), pytest.raises(email_service.EmailConfigurationError):
        email_service.send_email("alice@example.com", "Subject", "Body")


def test_production_smtp_rejects_unencrypted_credentials(app: Flask) -> None:
    """Prevent authentication credentials from crossing a plaintext SMTP link.

    Args:
        app: Isolated Flask application whose production-like TLS flag is off.

    Returns:
        None. A defined configuration error is raised before SMTP is opened.
    """
    configure_test_smtp(app)
    app.config["TESTING"] = False
    app.config["SMTP_STARTTLS"] = False

    with app.app_context(), pytest.raises(email_service.EmailConfigurationError):
        email_service.send_email("alice@example.com", "Subject", "Body")


def test_verification_email_uses_configured_public_base_url(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Build account links from APP_BASE_URL rather than the request Host.

    Args:
        app: Isolated Flask application containing public URL configuration.
        monkeypatch: Pytest helper used to capture delivery without SMTP.

    Returns:
        None. Assertions verify the trusted URL and intended recipient.
    """
    configure_test_smtp(app)
    observed: dict[str, str] = {}
    monkeypatch.setattr(
        email_service,
        "send_email",
        lambda recipient, subject, body: observed.update(
            {"recipient": recipient, "subject": subject, "body": body}
        ),
    )
    user = SimpleNamespace(username="Alice", email="alice@example.com")

    # The production dispatcher runs with an application context only; this
    # regression check ensures link generation does not require a request.
    with app.app_context():
        account_service.send_verification_email(user, "raw-token")

    assert observed["recipient"] == "alice@example.com"
    assert "https://stocks.example.test/verify-email/raw-token" in observed["body"]
    assert "attacker.invalid" not in observed["body"]


def test_account_email_cli_sends_self_addressed_smtp_check(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Require the deployment command to exercise the shared SMTP sender."""
    observed: dict[str, str] = {}
    monkeypatch.setattr(
        email_service,
        "send_email",
        lambda recipient, subject, body: observed.update(
            {"recipient": recipient, "subject": subject, "body": body}
        ),
    )

    result = app.test_cli_runner().invoke(args=["check-account-email"])

    assert result.exit_code == 0
    assert "accepted by SMTP" in result.output
    assert observed["recipient"] == app.config["SMTP_USERNAME"]
    assert "deployment email check" in observed["subject"]
    assert "deployed website" in observed["body"]


def test_account_email_cli_fails_closed_without_exposing_configuration(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Return a failed command when SMTP rejects the deployment smoke."""
    def reject_delivery(recipient: str, subject: str, body: str) -> None:
        del recipient, subject, body
        raise email_service.EmailDeliveryError("provider-secret-detail")

    monkeypatch.setattr(email_service, "send_email", reject_delivery)

    result = app.test_cli_runner().invoke(args=["check-account-email"])

    assert result.exit_code == 1
    assert "account-email delivery check failed" in result.output
    assert "provider-secret-detail" not in result.output
