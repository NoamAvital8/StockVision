"""Operational smoke check that the configured real SMTP account can
actually deliver mail. This never runs on an ordinary machine or in CI: it
is skipped unless a developer explicitly opts in with RUN_LIVE_EMAIL_TEST=1
and has real credentials in stockvision_landing/.env, matching the existing
RUN_LIVE_PREDICTION_TEST pattern for the live prediction service. Real
credentials are read from .env at run time and are never hardcoded here, so
this file is safe to commit.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = PROJECT_ROOT / "stockvision_landing" / ".env"
REQUIRED_KEYS = ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM_EMAIL")


def _real_smtp_settings() -> dict[str, str]:
    """Read whatever SMTP_* values are set in the real, gitignored .env file.
    :return: The subset of REQUIRED_KEYS present with a non-empty value.
    """
    if not ENV_FILE.exists():
        return {}
    values = dotenv_values(ENV_FILE)
    return {key: values[key] for key in REQUIRED_KEYS if values.get(key)}


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_EMAIL_TEST") != "1",
    reason="set RUN_LIVE_EMAIL_TEST=1 to run this against a real SMTP account",
)
def test_configured_smtp_account_delivers_a_real_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send one real, self-addressed message through the SMTP account
    configured in stockvision_landing/.env, proving the credentials
    actually authenticate and the server accepts a message for delivery.
    This is the same check the registration/verification flow depends on.
    """
    real_settings = _real_smtp_settings()
    if len(real_settings) < len(REQUIRED_KEYS):
        pytest.skip(
            "stockvision_landing/.env is missing one or more of "
            f"{REQUIRED_KEYS}; cannot run the live SMTP check"
        )

    for key, value in real_settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SMTP_STARTTLS", "1")

    import sys

    web_root = PROJECT_ROOT / "stockvision_landing" / "web"
    if str(web_root) not in sys.path:
        sys.path.insert(0, str(web_root))
    from website import create_app
    from website.services import email_service

    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    with application.app_context():
        email_service.send_email(
            real_settings["SMTP_USERNAME"],
            "StockVision live SMTP smoke test",
            "This automated test confirms the configured SMTP account can "
            "authenticate and send mail for account verification.",
        )


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_EMAIL_TEST") != "1",
    reason="set RUN_LIVE_EMAIL_TEST=1 to run this against a real SMTP account",
)
def test_registration_sends_a_real_verification_email_and_verifies_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Register through the real /register route with account-email
    verification turned on and no mocking of the SMTP layer, then follow
    the real emailed link through to a verified, logged-in account: proves
    the website itself (not just the email service in isolation) sends a
    real, deliverable verification email, and that the exact token carried
    in that email is the one that unlocks the account. The new account's
    own address is the configured SMTP account, so a person can also open
    that inbox afterward and see the real verification email.
    """
    real_settings = _real_smtp_settings()
    if len(real_settings) < len(REQUIRED_KEYS):
        pytest.skip(
            "stockvision_landing/.env is missing one or more of "
            f"{REQUIRED_KEYS}; cannot run the live SMTP check"
        )

    for key, value in real_settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SMTP_STARTTLS", "1")

    import sys

    web_root = PROJECT_ROOT / "stockvision_landing" / "web"
    if str(web_root) not in sys.path:
        sys.path.insert(0, str(web_root))
    from website import create_app, db
    from website.models import AccountToken, User
    from website.services import account_service
    from website.services.account_email_dispatcher import AccountEmailDispatcher

    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "EMAIL_VERIFICATION_REQUIRED": True,
        }
    )

    # Spy on the real sender instead of replacing it: the actual SMTP send
    # still happens exactly as it would for a real user, but the test also
    # captures the raw token carried in that real email so it can submit
    # the same link a person would click.
    captured: dict[str, str] = {}
    real_send_verification_email = account_service.send_verification_email

    def _capturing_send_verification_email(user: object, raw_token: str) -> None:
        captured["token"] = raw_token
        real_send_verification_email(user, raw_token)

    monkeypatch.setattr(
        account_service,
        "send_verification_email",
        _capturing_send_verification_email,
    )

    client = application.test_client()
    password = "StrongPass123!"
    response = client.post(
        "/register",
        data={
            "username": "LiveEmailCheck",
            "email": real_settings["SMTP_USERNAME"],
            "password": password,
            "confirm_password": password,
        },
    )
    assert response.status_code == 302

    dispatcher = application.extensions.get("account_email_dispatcher")
    assert isinstance(dispatcher, AccountEmailDispatcher)
    # The background dispatcher thread never starts under TESTING, so the
    # queued verification email is processed synchronously here.
    assert dispatcher.run_one() is True
    assert "token" in captured, (
        "send_verification_email was never called, so no real email was sent"
    )

    # Login is rejected before the real link is followed.
    assert client.post(
        "/login",
        data={"email": real_settings["SMTP_USERNAME"], "password": password},
    ).status_code == 403

    # This is the exact link a real user would click from their inbox.
    verify_response = client.post(f"/verify-email/{captured['token']}")
    assert verify_response.status_code == 302

    with application.app_context():
        user = User.query.filter_by(email=real_settings["SMTP_USERNAME"]).one()
        assert user.email_verified_at is not None
        token = AccountToken.query.filter_by(user_id=user.id).one()
        assert token.used_at is not None

    assert client.post(
        "/login",
        data={"email": real_settings["SMTP_USERNAME"], "password": password},
    ).status_code == 302

    with application.app_context():
        db.session.delete(User.query.filter_by(email=real_settings["SMTP_USERNAME"]).one())
        db.session.commit()


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_EMAIL_TEST") != "1",
    reason="set RUN_LIVE_EMAIL_TEST=1 to run this against a real SMTP account",
)
def test_forgot_password_sends_a_real_reset_email_and_replaces_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Submit the real /forgot-password route with no SMTP mocking, follow
    the real emailed link through to a completed reset, and confirm the
    account's credential was actually replaced: the old password is no
    longer accepted and the new one is, using the same real token a person
    would receive by email.
    """
    real_settings = _real_smtp_settings()
    if len(real_settings) < len(REQUIRED_KEYS):
        pytest.skip(
            "stockvision_landing/.env is missing one or more of "
            f"{REQUIRED_KEYS}; cannot run the live SMTP check"
        )

    for key, value in real_settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SMTP_STARTTLS", "1")

    import sys

    web_root = PROJECT_ROOT / "stockvision_landing" / "web"
    if str(web_root) not in sys.path:
        sys.path.insert(0, str(web_root))
    from website import create_app, db
    from website.models import User, utc_now
    from website.services import account_service
    from website.services.account_email_dispatcher import AccountEmailDispatcher

    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "EMAIL_VERIFICATION_REQUIRED": True,
        }
    )
    old_password = "StrongPass123!"
    new_password = "AnotherStrong2@"
    with application.app_context():
        user = User(
            username="LiveResetCheck",
            email=real_settings["SMTP_USERNAME"],
            email_verified_at=utc_now(),
        )
        user.set_password(old_password)
        db.session.add(user)
        db.session.commit()

    captured: dict[str, str] = {}
    real_send_password_reset_email = account_service.send_password_reset_email

    def _capturing_send_password_reset_email(user: object, raw_token: str) -> None:
        captured["token"] = raw_token
        real_send_password_reset_email(user, raw_token)

    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        _capturing_send_password_reset_email,
    )

    client = application.test_client()
    response = client.post(
        "/forgot-password",
        data={"email": real_settings["SMTP_USERNAME"]},
    )
    assert response.status_code == 200

    dispatcher = application.extensions.get("account_email_dispatcher")
    assert isinstance(dispatcher, AccountEmailDispatcher)
    assert dispatcher.run_one() is True
    assert "token" in captured, (
        "send_password_reset_email was never called, so no real email was sent"
    )

    # This is the exact link a real user would click from their inbox.
    reset_response = client.post(
        f"/reset-password/{captured['token']}",
        data={"password": new_password, "confirm_password": new_password},
    )
    assert reset_response.status_code == 302

    with application.app_context():
        stored_user = User.query.filter_by(email=real_settings["SMTP_USERNAME"]).one()
        assert stored_user.check_password(new_password)
        assert not stored_user.check_password(old_password)
        assert new_password not in stored_user.password_hash

    # The old password is rejected everywhere; only the new one works.
    assert client.post(
        "/login",
        data={"email": real_settings["SMTP_USERNAME"], "password": old_password},
    ).status_code == 401
    assert client.post(
        "/login",
        data={"email": real_settings["SMTP_USERNAME"], "password": new_password},
    ).status_code == 302

    with application.app_context():
        db.session.delete(
            User.query.filter_by(email=real_settings["SMTP_USERNAME"]).one()
        )
        db.session.commit()
