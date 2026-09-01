"""Integration tests for verified email and one-use password recovery."""

from __future__ import annotations

from datetime import timedelta

import pytest
from flask import Flask
from flask.testing import FlaskClient

from website import create_app, db
from website.models import AccountEmailThrottle, AccountToken, User, utc_now
from website.services import account_service
from website.services.account_email_dispatcher import AccountEmailDispatcher

from .helpers import DEFAULT_PASSWORD, create_user, email_for, login_as, registration_data


NEW_PASSWORD = "AnotherStrong2@"


def dispatcher_for(app: Flask) -> AccountEmailDispatcher:
    """Return the deterministic account-email dispatcher for one test app.

    Args:
        app: Isolated Flask application created by the test fixture.

    Returns:
        App-owned dispatcher whose background thread is disabled in tests.

    Raises:
        AssertionError: If the application wiring did not install a dispatcher.
    """
    dispatcher = app.extensions.get("account_email_dispatcher")
    assert isinstance(dispatcher, AccountEmailDispatcher)
    return dispatcher


@pytest.mark.parametrize(
    "password",
    [
        "",
        "Short1!",
        "nouppercase1!",
        "NOLOWERCASE1!",
        "NoDigitsHere!",
        "NoSpecial123",
        "Has Space1!",
        "A1!" + "a" * 126,
    ],
)
def test_password_policy_rejects_unsupported_passwords(password: str) -> None:
    """Reject each password that violates one required regex condition.

    Args:
        password: Candidate password missing one required property.

    Returns:
        None. The assertion verifies a defined validation error.
    """
    with pytest.raises(account_service.PasswordValidationError):
        account_service.validate_new_password(password, password)


def test_password_policy_accepts_boundaries_and_required_classes() -> None:
    """Accept valid passwords at the minimum and maximum supported lengths.

    Args:
        None.

    Returns:
        None. The assertions verify both accepted boundaries.
    """
    minimum = "Aa1!aaaa"
    maximum = "Aa1!" + "x" * 124

    assert account_service.validate_new_password(minimum, minimum) == minimum
    assert account_service.validate_new_password(maximum, maximum) == maximum


def test_verification_link_requires_confirmation_and_allows_login(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify email only on POST and permit login after one successful consume.

    Args:
        app: Isolated Flask application that owns the test database.
        client: Flask client used for registration, verification, and login.
        monkeypatch: Pytest helper used to capture email without SMTP.

    Returns:
        None. Assertions verify confirmation, one-use state, and authentication.
    """
    delivered: dict[str, str] = {}
    app.config["EMAIL_VERIFICATION_REQUIRED"] = True
    monkeypatch.setattr(
        account_service,
        "send_verification_email",
        lambda user, raw_token: delivered.update({"token": raw_token}),
    )
    assert client.post("/register", data=registration_data("Alice")).status_code == 302
    assert dispatcher_for(app).run_one() is True
    assert login_as(client, "Alice").status_code == 403

    get_response = client.get(f"/verify-email/{delivered['token']}")

    assert get_response.status_code == 200
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        token = AccountToken.query.filter_by(user_id=user.id).one()
        assert user.email_verified_at is None
        assert token.used_at is None

    post_response = client.post(f"/verify-email/{delivered['token']}")

    assert post_response.status_code == 302
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        token = AccountToken.query.filter_by(user_id=user.id).one()
        assert user.email_verified_at is not None
        assert token.used_at is not None
    assert client.post(f"/verify-email/{delivered['token']}").status_code == 400
    assert login_as(client, "Alice").status_code == 302
    assert client.get("/dashboard").status_code == 200


def test_forgot_password_returns_same_response_for_known_and_unknown_email(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Avoid account enumeration while emailing only the existing account.

    Args:
        app: Isolated Flask application containing one known account.
        client: Flask client used to submit both forgot-password requests.
        monkeypatch: Pytest helper used to capture email without SMTP.

    Returns:
        None. Assertions compare responses and inspect the stored hashed token.
    """
    user = create_user(app, "Alice")
    delivered: dict[str, str] = {}
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda recipient, raw_token: delivered.update(
            {"email": recipient.email, "token": raw_token}
        ),
    )

    known = client.post("/forgot-password", data={"email": email_for("Alice")})
    unknown = client.post("/forgot-password", data={"email": "missing@example.com"})
    assert dispatcher_for(app).drain() == 2

    assert known.status_code == unknown.status_code == 200
    assert known.get_data(as_text=True) == unknown.get_data(as_text=True)
    assert delivered["email"] == email_for("Alice")
    with app.app_context():
        token = AccountToken.query.filter_by(
            user_id=user.id,
            purpose=account_service.RESET_PASSWORD_PURPOSE,
        ).one()
        assert token.token_digest == account_service.hash_account_token(
            delivered["token"]
        )
        assert delivered["token"] not in token.token_digest


def test_resend_verification_is_refused_when_smtp_is_not_configured(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Refuse a resend outright when SMTP is not configured, rather than
    returning the normal generic "check your email" response for a
    message that can never arrive. This is safe against account
    enumeration: whether SMTP is configured is a server-wide fact with no
    relationship to any particular email address.
    """
    create_user(app, "Alice", verified=False)
    app.config["SMTP_PASSWORD"] = ""

    response = client.post(
        "/resend-verification",
        data={"email": email_for("Alice")},
    )

    assert response.status_code == 503
    assert dispatcher_for(app).drain() == 0


@pytest.mark.parametrize(
    ("path", "expected_message"),
    [
        ("/resend-verification", "לא ניתן לתזמן את אימייל האימות כרגע"),
        ("/forgot-password", "לא ניתן לתזמן אימייל לשחזור הסיסמה כרגע"),
    ],
)
def test_account_email_request_reports_an_unavailable_dispatch_queue(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    expected_message: str,
) -> None:
    """Return a visible error instead of claiming a rejected event was sent.

    Args:
        app: Isolated Flask application that owns the bounded dispatcher.
        client: Flask client used to submit the account-email request.
        monkeypatch: Pytest helper that simulates a full or stopped queue.
        path: Verification or password-recovery route under test.
        expected_message: Route-specific Hebrew failure text.

    Returns:
        None. Assertions verify HTTP 503 and visible truthful feedback.
    """
    dispatcher = dispatcher_for(app)
    monkeypatch.setattr(dispatcher, "enqueue", lambda email, purpose: False)

    response = client.post(path, data={"email": "alice@example.com"})

    assert response.status_code == 503
    assert expected_message in response.get_data(as_text=True)
    assert dispatcher.pending_count == 0


def test_forgot_password_is_refused_when_smtp_is_not_configured(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Refuse a reset request outright when SMTP is not configured, for
    the same reason as resend-verification: the normal generic response
    would promise an email that can never be delivered.
    """
    create_user(app, "Alice")
    app.config["SMTP_PASSWORD"] = ""

    response = client.post(
        "/forgot-password",
        data={"email": email_for("Alice")},
    )

    assert response.status_code == 503
    assert dispatcher_for(app).drain() == 0


def test_verification_resend_is_generic_and_obeys_account_cooldown(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send at most one verification email per account in five minutes.

    Args:
        app: Isolated Flask application containing an unverified account.
        client: Flask client used to request repeated verification messages.
        monkeypatch: Pytest helper used to count email calls without SMTP.

    Returns:
        None. Assertions verify generic output and cooldown enforcement.
    """
    create_user(app, "Alice", verified=False)
    delivered: list[str] = []
    monkeypatch.setattr(
        account_service,
        "send_verification_email",
        lambda user, raw_token: delivered.append(raw_token),
    )

    first = client.post(
        "/resend-verification",
        data={"email": email_for("Alice")},
    )
    second = client.post(
        "/resend-verification",
        data={"email": email_for("Alice")},
    )
    unknown = client.post(
        "/resend-verification",
        data={"email": "missing@example.com"},
    )
    assert dispatcher_for(app).drain() == 3

    assert first.status_code == second.status_code == unknown.status_code == 200
    assert first.get_data(as_text=True) == unknown.get_data(as_text=True)
    assert "חמש דקות" in first.get_data(as_text=True)
    assert delivered and len(delivered) == 1
    with app.app_context():
        assert AccountToken.query.filter_by(
            purpose=account_service.VERIFY_EMAIL_PURPOSE
        ).count() == 1


def test_verified_account_resend_is_explained_without_sending_email(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep verified-account resends safe, clear, and observable.

    Args:
        app: Isolated Flask application containing a verified account.
        client: Flask client used to request another verification message.
        monkeypatch: Pytest helper used to reject any unexpected delivery.
        caplog: Pytest log capture used to inspect identifier-free diagnostics.

    Returns:
        None. Assertions prove no token or email is created for a verified user.
    """
    create_user(app, "AlreadyVerified")
    monkeypatch.setattr(
        account_service,
        "send_verification_email",
        lambda user, raw_token: pytest.fail("verified account received email"),
    )
    caplog.set_level("INFO")

    response = client.post(
        "/resend-verification",
        data={"email": email_for("AlreadyVerified")},
    )
    assert dispatcher_for(app).run_one() is True

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "אם החשבון כבר אומת, לא נשלח אימייל נוסף" in html
    assert email_for("AlreadyVerified") not in caplog.text
    assert "already verified" in caplog.text
    with app.app_context():
        assert AccountToken.query.count() == 0


def test_password_reset_is_one_use_and_invalidates_existing_sessions(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reset the hash once and reject old credentials, tokens, and sessions.

    Args:
        app: Isolated Flask application containing a verified account.
        client: First Flask client that holds a pre-reset authenticated session.
        monkeypatch: Pytest helper used to capture reset email without SMTP.

    Returns:
        None. Assertions verify password replacement and session-version logout.
    """
    create_user(app, "Alice")
    assert login_as(client, "Alice").status_code == 302
    assert client.get("/dashboard").status_code == 200
    delivered: dict[str, str] = {}
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda user, raw_token: delivered.update({"token": raw_token}),
    )
    recovery_client = app.test_client()
    assert recovery_client.post(
        "/forgot-password",
        data={"email": email_for("Alice")},
    ).status_code == 200
    assert dispatcher_for(app).run_one() is True
    token = delivered["token"]

    weak_response = recovery_client.post(
        f"/reset-password/{token}",
        data={"password": "weak", "confirm_password": "weak"},
    )
    assert weak_response.status_code == 400
    with app.app_context():
        assert AccountToken.query.one().used_at is None

    reset_response = recovery_client.post(
        f"/reset-password/{token}",
        data={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
    )

    assert reset_response.status_code == 302
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        assert user.session_version == 1
        assert user.check_password(NEW_PASSWORD)
        assert not user.check_password(DEFAULT_PASSWORD)
        assert user.password_hash != NEW_PASSWORD
        assert NEW_PASSWORD not in user.password_hash
        assert AccountToken.query.one().used_at is not None
    assert recovery_client.post(
        f"/reset-password/{token}",
        data={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
    ).status_code == 400
    assert client.get("/dashboard").status_code == 302
    assert client.post(
        "/login",
        data={"email": email_for("Alice"), "password": DEFAULT_PASSWORD},
    ).status_code == 401
    assert client.post(
        "/login",
        data={"email": email_for("Alice"), "password": NEW_PASSWORD},
    ).status_code == 302


def test_password_reset_verifies_an_unverified_accounts_email(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Treat possession of the reset email as proof of email ownership.

    Args:
        app: Isolated Flask application containing an unverified account.
        client: Flask client requesting and consuming the recovery link.
        monkeypatch: Pytest helper used to capture reset email without SMTP.

    Returns:
        None. The reset verifies the account and stores the new password hash.
    """
    create_user(app, "Unverified", verified=False)
    delivered: dict[str, str] = {}
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda user, raw_token: delivered.update({"token": raw_token}),
    )

    assert client.post(
        "/forgot-password",
        data={"email": email_for("Unverified")},
    ).status_code == 200
    assert dispatcher_for(app).run_one() is True
    response = client.post(
        f"/reset-password/{delivered['token']}",
        data={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
    )

    assert response.status_code == 302
    with app.app_context():
        user = User.query.filter_by(email=email_for("Unverified")).one()
        assert user.email_verified_at is not None
        assert user.check_password(NEW_PASSWORD)
        assert user.password_hash != NEW_PASSWORD


def test_expired_password_reset_token_is_rejected(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Reject a reset token whose one-hour lifetime already elapsed.

    Args:
        app: Isolated Flask application containing a verified account.
        client: Flask client used to open the expired link.

    Returns:
        None. The assertion verifies a controlled invalid-link response.
    """
    user = create_user(app, "Alice")
    with app.app_context():
        persisted = db.session.get(User, user.id)
        issued = account_service.issue_account_token(
            persisted,
            account_service.RESET_PASSWORD_PURPOSE,
            now=utc_now() - timedelta(hours=2),
        )
        assert issued is not None
        _, raw_token = issued
        db.session.commit()

    assert client.get(f"/reset-password/{raw_token}").status_code == 400


def test_email_delivery_failure_discards_token_and_allows_immediate_retry(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Remove a failed token/cooldown so an immediate retry can be delivered.

    Args:
        app: Isolated Flask application containing a verified account.
        client: Flask client used to request password recovery.
        monkeypatch: Pytest helper used to simulate an SMTP failure.

    Returns:
        None. Assertions verify cleanup followed by successful immediate retry.
    """
    create_user(app, "Alice")

    def fail_delivery(user: User, raw_token: str) -> None:
        """Raise the defined delivery failure for the route under test.

        Args:
            user: Account that would have received the email.
            raw_token: Raw token that must not remain usable.

        Returns:
            None. The function always raises.

        Raises:
            account_service.email_service.EmailDeliveryError: Always.
        """
        raise account_service.email_service.EmailDeliveryError("offline")

    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        fail_delivery,
    )

    response = client.post(
        "/forgot-password",
        data={"email": email_for("Alice")},
    )
    assert dispatcher_for(app).run_one() is True

    assert response.status_code == 200
    with app.app_context():
        assert AccountToken.query.count() == 0
        assert AccountEmailThrottle.query.count() == 0

    delivered: list[str] = []
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda user, raw_token: delivered.append(raw_token),
    )
    retry = client.post(
        "/forgot-password",
        data={"email": email_for("Alice")},
    )
    assert dispatcher_for(app).run_one() is True

    assert retry.status_code == 200
    assert len(delivered) == 1
    with app.app_context():
        assert AccountToken.query.count() == 1
        assert AccountEmailThrottle.query.count() == 1


def test_account_recovery_routes_enforce_their_defined_rate_limits() -> None:
    """Return HTTP 429 immediately after each configured POST allowance.

    Args:
        None.

    Returns:
        None. Assertions cover forgot, resend, reset, and verify limits.
    """
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_STORAGE_URI": "memory://",
            "RATELIMIT_KEY_PREFIX": "account-recovery-limit-tests",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_USERNAME": "mailer@example.test",
            "SMTP_PASSWORD": "test-only-password",
            "SMTP_FROM_EMAIL": "mailer@example.test",
        }
    )
    rate_client = application.test_client()

    for _ in range(3):
        assert rate_client.post(
            "/forgot-password",
            data={"email": "missing@example.com"},
        ).status_code == 200
    assert rate_client.post(
        "/forgot-password",
        data={"email": "missing@example.com"},
    ).status_code == 429

    for _ in range(3):
        assert rate_client.post(
            "/resend-verification",
            data={"email": "missing@example.com"},
        ).status_code == 200
    assert rate_client.post(
        "/resend-verification",
        data={"email": "missing@example.com"},
    ).status_code == 429

    for _ in range(5):
        assert rate_client.post(
            "/reset-password/invalid-token",
            data={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
        ).status_code == 400
    assert rate_client.post(
        "/reset-password/invalid-token",
        data={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD},
    ).status_code == 429

    for _ in range(10):
        assert rate_client.post("/verify-email/invalid-token").status_code == 400
    assert rate_client.post("/verify-email/invalid-token").status_code == 429


def test_forgot_limit_stops_requests_without_email_spam_and_isolates_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stop the fourth request, preserve cooldown, and isolate IP counters.

    Args:
        monkeypatch: Pytest helper used to replace real reset-email delivery.

    Returns:
        None. Assertions verify HTTP 429, one delivered email, and IP isolation.
    """
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_STORAGE_URI": "memory://",
            "RATELIMIT_KEY_PREFIX": "forgot-ip-and-email-cooldown-test",
            "SMTP_HOST": "smtp.example.test",
            "SMTP_USERNAME": "mailer@example.test",
            "SMTP_PASSWORD": "test-only-password",
            "SMTP_FROM_EMAIL": "mailer@example.test",
        }
    )
    create_user(application, "Alice")
    delivered: list[str] = []
    monkeypatch.setattr(
        account_service,
        "send_password_reset_email",
        lambda user, raw_token: delivered.append(raw_token),
    )
    rate_client = application.test_client()
    request_data = {"email": email_for("Alice")}
    first_ip = {"REMOTE_ADDR": "192.0.2.10"}

    for _ in range(3):
        assert rate_client.post(
            "/forgot-password",
            data=request_data,
            environ_overrides=first_ip,
        ).status_code == 200
    assert rate_client.post(
        "/forgot-password",
        data=request_data,
        environ_overrides=first_ip,
    ).status_code == 429
    assert dispatcher_for(application).drain() == 3
    assert len(delivered) == 1

    assert rate_client.post(
        "/forgot-password",
        data=request_data,
        environ_overrides={"REMOTE_ADDR": "192.0.2.11"},
    ).status_code == 200
    assert dispatcher_for(application).drain() == 1
    assert len(delivered) == 1
