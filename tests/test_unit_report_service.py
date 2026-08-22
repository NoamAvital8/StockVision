"""Unit coverage for bug-report email composition and error mapping."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from website.services import email_service
from website.services import report_service as service


@pytest.fixture
def user() -> SimpleNamespace:
    """Build the minimum authenticated-user shape required by email content.

    :return: A user-like object with deterministic username and email values.
    """
    return SimpleNamespace(username="Dana", email="dana@example.com")


def test_send_bug_report_uses_shared_smtp_and_preserves_user_text(
    app,
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace,
) -> None:
    """Deliver to the configured team inbox with the exact report text.

    :param app: Isolated Flask application with shared SMTP configuration.
    :param monkeypatch: Pytest helper replacing network email delivery.
    :param user: User-like report author included in the email.
    :return: Nothing. Assertions verify recipient, subject, and plain body.
    """
    captured: dict[str, str] = {}
    app.config["BUG_REPORT_EMAIL_TO"] = "team@example.com"

    def capture_email(recipient: str, subject: str, body: str) -> None:
        """Capture one shared-email call without opening a network connection.

        :param recipient: Destination team inbox.
        :param subject: Generated report subject.
        :param body: Generated plain-text report body.
        :return: Nothing. Values are copied into the test capture dictionary.
        """
        captured.update(recipient=recipient, subject=subject, body=body)

    monkeypatch.setattr(email_service, "send_email", capture_email)
    report_text = "Something is broken <script>alert(1)</script>"

    with app.app_context():
        service.send_bug_report(user, report_text, "/stocks/AAPL", "pytest-agent")

    assert captured["recipient"] == "team@example.com"
    assert "Dana" in captured["subject"]
    assert report_text in captured["body"]
    assert "Content-Type: text/html" not in captured["body"]


def test_bug_report_recipient_defaults_to_shared_smtp_username(app) -> None:
    """Use the already configured account inbox when no override is supplied.

    :param app: Isolated Flask app configured by the shared test fixture.
    :return: Nothing. The resolved recipient must equal ``SMTP_USERNAME``.
    """
    assert app.config["BUG_REPORT_EMAIL_TO"] == app.config["SMTP_USERNAME"]
    assert app.config["BUG_REPORT_EMAIL_TO"] == "mailer@example.test"


def test_send_bug_report_raises_configuration_error_for_missing_recipient(
    app,
    user: SimpleNamespace,
) -> None:
    """Reject delivery when neither override nor fallback recipient exists.

    :param app: Isolated Flask application whose recipient is cleared.
    :param user: User-like report author.
    :return: Nothing. The defined configuration exception is asserted.
    """
    app.config["BUG_REPORT_EMAIL_TO"] = ""

    with app.app_context(), pytest.raises(service.ReportConfigurationError):
        service.send_bug_report(user, "Something is broken", "/", "pytest-agent")


def test_send_bug_report_maps_shared_smtp_configuration_error(
    app,
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace,
) -> None:
    """Map generic SMTP configuration failures to the report-domain error.

    :param app: Isolated Flask application.
    :param monkeypatch: Pytest helper injecting the shared-email failure.
    :param user: User-like report author.
    :return: Nothing. The defined report configuration error is asserted.
    """
    def fail_configuration(recipient: str, subject: str, body: str) -> None:
        """Raise the shared email configuration failure deterministically.

        :param recipient: Unused destination email.
        :param subject: Unused report subject.
        :param body: Unused report body.
        :return: Nothing; the helper always raises.
        """
        del recipient, subject, body
        raise email_service.EmailConfigurationError("missing SMTP setting")

    monkeypatch.setattr(email_service, "send_email", fail_configuration)

    with app.app_context(), pytest.raises(service.ReportConfigurationError):
        service.send_bug_report(user, "Something is broken", "/", "pytest-agent")


def test_send_bug_report_maps_shared_smtp_delivery_error(
    app,
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace,
) -> None:
    """Map provider failures to the defined report-delivery error.

    :param app: Isolated Flask application.
    :param monkeypatch: Pytest helper injecting the shared-email failure.
    :param user: User-like report author.
    :return: Nothing. The defined report delivery error is asserted.
    """
    def fail_delivery(recipient: str, subject: str, body: str) -> None:
        """Raise the shared email provider failure deterministically.

        :param recipient: Unused destination email.
        :param subject: Unused report subject.
        :param body: Unused report body.
        :return: Nothing; the helper always raises.
        """
        del recipient, subject, body
        raise email_service.EmailDeliveryError("SMTP unavailable")

    monkeypatch.setattr(email_service, "send_email", fail_delivery)

    with app.app_context(), pytest.raises(service.ReportDeliveryError):
        service.send_bug_report(user, "Something is broken", "/", "pytest-agent")
