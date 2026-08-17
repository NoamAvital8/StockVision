from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "stockvision_landing" / "web"
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from website import create_app  # noqa: E402


BUG_REPORT_ENVIRONMENT_VARIABLES = (
    "BUG_REPORT_EMAIL_TO",
    "BUG_REPORT_SMTP_USERNAME",
    "BUG_REPORT_SMTP_PASSWORD",
    "BUG_REPORT_FROM_EMAIL",
    "BUG_REPORT_SMTP_HOST",
    "BUG_REPORT_SMTP_PORT",
)
ACCOUNT_EMAIL_ENVIRONMENT_VARIABLES = (
    "APP_BASE_URL",
    "EMAIL_VERIFICATION_REQUIRED",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "SMTP_FROM_EMAIL",
    "SMTP_STARTTLS",
    "SMTP_TIMEOUT_SECONDS",
)


@pytest.fixture(autouse=True)
def isolate_email_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from inheriting private email values from local settings.

    Args:
        monkeypatch: Pytest helper used to remove inherited environment values.

    Returns:
        None. Email-related environment variables are absent for each test.
    """
    for variable_name in (
        *BUG_REPORT_ENVIRONMENT_VARIABLES,
        *ACCOUNT_EMAIL_ENVIRONMENT_VARIABLES,
    ):
        monkeypatch.delenv(variable_name, raising=False)


@pytest.fixture
def app() -> Iterator[Flask]:
    """Create an isolated application with no live network service."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    yield application


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """Return a Flask test client for the isolated application."""
    return app.test_client()
