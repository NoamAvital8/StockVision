from __future__ import annotations

from types import SimpleNamespace

import pytest

from website.services import report_service as svc


def _make_fake_smtp(record, fail_on_send=False):
    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            record["host"] = host
            record["port"] = port
            record.setdefault("calls", [])

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            record["calls"].append("starttls")

        def login(self, username, password):
            record["calls"].append("login")
            record["login_username"] = username
            record["login_password"] = password

        def send_message(self, message):
            if fail_on_send:
                raise RuntimeError("smtp exploded")
            record["calls"].append("send_message")
            record["sent_message"] = message

    return FakeSMTP


@pytest.fixture
def user():
    return SimpleNamespace(username="Dana", email="dana@example.com")


def test_send_bug_report_success_sends_expected_message(app, monkeypatch, user):
    record = {}
    monkeypatch.setenv("BUG_REPORT_SMTP_USERNAME", "bot@example.com")
    monkeypatch.setenv("BUG_REPORT_SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("BUG_REPORT_EMAIL_TO", "team@example.com")
    monkeypatch.setattr(svc.smtplib, "SMTP", _make_fake_smtp(record))

    with app.app_context():
        svc.send_bug_report(user, "Something is broken", "/stocks/AAPL", "pytest-agent")

    assert record["calls"] == ["starttls", "login", "send_message"]
    assert record["login_username"] == "bot@example.com"
    message = record["sent_message"]
    assert message["To"] == "team@example.com"
    assert "Dana" in message["Subject"]
    assert "Something is broken" in message.get_content()


def test_send_bug_report_raises_configuration_error_when_password_missing(app, monkeypatch, user):
    record = {}
    monkeypatch.setenv("BUG_REPORT_SMTP_USERNAME", "bot@example.com")
    monkeypatch.delenv("BUG_REPORT_SMTP_PASSWORD", raising=False)
    monkeypatch.setattr(svc.smtplib, "SMTP", _make_fake_smtp(record))

    with app.app_context():
        with pytest.raises(svc.ReportConfigurationError):
            svc.send_bug_report(user, "Something is broken", "/stocks/AAPL", "pytest-agent")

    assert "calls" not in record


def test_send_bug_report_wraps_smtp_failures_in_delivery_error(app, monkeypatch, user):
    record = {}
    monkeypatch.setenv("BUG_REPORT_SMTP_USERNAME", "bot@example.com")
    monkeypatch.setenv("BUG_REPORT_SMTP_PASSWORD", "app-password")
    monkeypatch.setenv("BUG_REPORT_EMAIL_TO", "team@example.com")
    monkeypatch.setattr(svc.smtplib, "SMTP", _make_fake_smtp(record, fail_on_send=True))

    with app.app_context():
        with pytest.raises(svc.ReportDeliveryError):
            svc.send_bug_report(user, "Something is broken", "/stocks/AAPL", "pytest-agent")
