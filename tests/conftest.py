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
TURNSTILE_ENVIRONMENT_VARIABLES = (
    "TURNSTILE_ENABLED",
    "TURNSTILE_TEST_MODE",
    "TURNSTILE_SITE_KEY",
    "TURNSTILE_SECRET_KEY",
    "TURNSTILE_EXPECTED_ACTION",
    "TURNSTILE_EXPECTED_HOSTNAME",
    "TURNSTILE_TIMEOUT_SECONDS",
)
HOME_MARKET_ENVIRONMENT_VARIABLES = (
    "HOME_MARKET_DATA_ENABLED",
    "HOME_MARKET_CACHE_TTL_SECONDS",
)
MARKET_NEWS_ENVIRONMENT_VARIABLES = (
    "MARKET_NEWS_ENABLED",
    "MARKET_NEWS_CACHE_TTL_SECONDS",
)
PROXY_ENVIRONMENT_VARIABLES = (
    "TRUSTED_PROXY_HOPS",
)
FORUM_VIDEO_ENVIRONMENT_VARIABLES = (
    "FORUM_VIDEO_MAX_BYTES",
    "FORUM_VIDEO_PROBE_TIMEOUT_SECONDS",
    "CLAMAV_HOST",
    "CLAMAV_PORT",
    "CLAMAV_TIMEOUT_SECONDS",
    "FORUM_VIDEO_VIRUS_SCAN_REQUIRED",
    "FORUM_MEDIA_VIRUS_SCAN_REQUIRED",
)
CHAT_ENVIRONMENT_VARIABLES = (
    "CHAT_IMAGE_MAX_BYTES",
    "CHAT_VIDEO_MAX_BYTES",
    "CHAT_DEMO_SEED_ENABLED",
    "CHAT_DEMO_PASSWORD",
)


@pytest.fixture(autouse=True)
def isolate_email_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from inheriting private service values from local settings.

    :param monkeypatch: Pytest helper used to remove inherited environment
        values.
    :return: Nothing. Email and Turnstile environment variables are absent for
        each test.
    """
    for variable_name in (
        *BUG_REPORT_ENVIRONMENT_VARIABLES,
        *ACCOUNT_EMAIL_ENVIRONMENT_VARIABLES,
        *TURNSTILE_ENVIRONMENT_VARIABLES,
        *HOME_MARKET_ENVIRONMENT_VARIABLES,
        *MARKET_NEWS_ENVIRONMENT_VARIABLES,
        *PROXY_ENVIRONMENT_VARIABLES,
        *FORUM_VIDEO_ENVIRONMENT_VARIABLES,
        *CHAT_ENVIRONMENT_VARIABLES,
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
    schema on that shared server, and the connection pool is capped at one
    connection and explicitly disposed afterward. Hundreds of tests each
    creating a full default pool (5 + 10 overflow) and relying on garbage
    collection to eventually close it exhausts PostgreSQL's max_connections
    well before the suite finishes ("FATAL: sorry, too many clients
    already"). The pool is 2, not 1: create_app() briefly needs two
    connections at once during startup (the ORM session used by
    db.create_all()/seeding is not always released before a separate
    schema-inspection call opens its own), and a pool of exactly 1 with no
    overflow room turned that race into a 30-second timeout instead of a
    normal, fast sequential handoff.
    :return: A configured Flask application, torn down after the test.
    """
    database_uri = os.environ.get("TEST_DATABASE_URL", "sqlite://")
    test_config: dict[str, object] = {
        "TESTING": True,
        "LIVE_PREDICTIONS_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": database_uri,
        # Present so smtp_configuration_is_ready() is True by default for
        # any test that turns EMAIL_VERIFICATION_REQUIRED on: auth.py now
        # refuses registration/resend/forgot-password up front when SMTP
        # is not configured, so a test exercising those flows needs this
        # even though it always mocks the real send function and never
        # opens a real connection. A test that wants the "SMTP is not
        # configured" case can still set SMTP_PASSWORD (or another field)
        # back to "" on its own app after creation.
        "SMTP_HOST": "smtp.example.test",
        "SMTP_USERNAME": "mailer@example.test",
        "SMTP_PASSWORD": "test-only-password",
        "SMTP_FROM_EMAIL": "mailer@example.test",
    }
    if database_uri != "sqlite://":
        test_config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_size": 2,
            "max_overflow": 0,
        }
    application = create_app(test_config)
    yield application
    if database_uri != "sqlite://":
        with application.app_context():
            db.drop_all()
            db.engine.dispose()


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """Return a Flask test client for the isolated application."""
    return app.test_client()
