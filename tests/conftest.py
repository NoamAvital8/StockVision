from __future__ import annotations

import os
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

from website import create_app, db  # noqa: E402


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
    """Create an isolated application with no live network service.
    Defaults to an in-memory SQLite database, which is fresh and isolated
    per test with no explicit teardown needed. When TEST_DATABASE_URL is
    set (CI points it at a throwaway PostgreSQL service container so the
    same suite also exercises the real production database engine), every
    table is dropped after the test so the next one starts from a clean
    schema on that shared server.
    :return: A configured Flask application, torn down after the test.
    """
    database_uri = os.environ.get("TEST_DATABASE_URL", "sqlite://")
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": database_uri,
        }
    )
    yield application
    if database_uri != "sqlite://":
        with application.app_context():
            db.drop_all()


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """Return a Flask test client for the isolated application."""
    return app.test_client()
