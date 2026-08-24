from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import func

from website.models import AccountToken, User
from website.services import account_service
from website.services.account_email_dispatcher import AccountEmailDispatcher

from .helpers import DEFAULT_PASSWORD, create_user, email_for, registration_data


def test_registration_email_field_supports_full_ltr_addresses(client: FlaskClient) -> None:
    """Keep long Latin email input left-to-right and aligned with DB capacity.

    :param client: Anonymous Flask client rendering the registration form.
    :return: Nothing. Source attributes prevent RTL caret/clipping confusion.
    """
    html = client.get("/register").get_data(as_text=True)
    assert 'id="email"' in html
    assert 'dir="ltr"' in html
    assert 'maxlength="255"' in html


def test_registration_creates_hashed_unverified_user_and_sends_token(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new registration requires the emailed one-use verification token.

    Args:
        app: Isolated Flask application that owns the test database.
        client: Flask client used to submit the registration form.
        monkeypatch: Pytest helper used to replace real email delivery.

    Returns:
        None. Assertions verify hashing, token storage, and logged-out state.
    """
    delivered = {}
    app.config["EMAIL_VERIFICATION_REQUIRED"] = True
    monkeypatch.setattr(
        account_service,
        "send_verification_email",
        lambda user, raw_token: delivered.update(
            {"email": user.email, "raw_token": raw_token}
        ),
    )

    response = client.post("/register", data=registration_data("Alice"))
    dispatcher = app.extensions["account_email_dispatcher"]
    assert isinstance(dispatcher, AccountEmailDispatcher)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    assert delivered == {}
    with app.app_context():
        assert User.query.filter_by(email=email_for("Alice")).count() == 1
        assert AccountToken.query.count() == 0

    assert dispatcher.run_one() is True
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        assert user.password_hash != DEFAULT_PASSWORD
        assert user.check_password(DEFAULT_PASSWORD)
        assert user.email_verified_at is None
        token = AccountToken.query.filter_by(
            user_id=user.id,
            purpose=account_service.VERIFY_EMAIL_PURPOSE,
        ).one()
        assert token.token_digest == account_service.hash_account_token(
            delivered["raw_token"]
        )
        assert delivered["raw_token"] not in token.token_digest
    assert delivered["email"] == email_for("Alice")
    assert client.get("/dashboard").status_code == 302


def test_registration_is_refused_when_smtp_is_not_configured(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Refuse registration outright when verification is required but SMTP
    is not configured, instead of creating an account nobody can ever
    verify. Before this guard existed, the account was created, the
    dispatcher's send attempt failed and silently deleted the just-issued
    token, and the user was left permanently unverified with no visible
    error and nothing a resend could fix.
    """
    app.config["EMAIL_VERIFICATION_REQUIRED"] = True
    app.config["SMTP_PASSWORD"] = ""

    response = client.post("/register", data=registration_data("Alice"))

    assert response.status_code == 503
    with app.app_context():
        assert User.query.filter_by(email=email_for("Alice")).count() == 0


def test_duplicate_registration_returns_conflict(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A duplicate email is rejected even when the username is different."""
    # the create_user function uses the email_for function
    # that receives a name and creates a deterministic email for this name.
    # so here we create a user called Alice
    create_user(app, "Alice")

    # The second user has a different name but deliberately reuses Alice's email.
    payload = registration_data("Bob")
    payload["email"] = email_for("Alice")
    response = client.post("/register", data=payload)
    # the request could not be completed because it conflicts with the current state of the target resource
    assert response.status_code == 409
    with app.app_context():
        # make sure thar the first Alice is still in the db.
        assert User.query.filter_by(email=email_for("Alice")).count() == 1
        assert User.query.filter_by(username="Bob").count() == 0


def test_duplicate_username_returns_conflict_case_insensitively(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A duplicate username with another email returns HTTP 409."""
    create_user(app, "Alice")
    payload = registration_data("Bob")
    payload["username"] = "aLiCe"

    response = client.post("/register", data=payload)

    assert response.status_code == 409
    with app.app_context():
        assert User.query.filter(func.lower(User.username) == "alice").count() == 1
        assert User.query.filter_by(email=email_for("Bob")).count() == 0


@pytest.mark.parametrize(
    "field",
    ["username", "email", "password", "confirm_password"],
)
def test_registration_missing_required_field_returns_bad_request(
    client: FlaskClient,
    field: str,
) -> None:
    """Every missing required registration field produces HTTP 400."""
    # we create a user called Alice
    payload = registration_data("Alice")
    # we change one of the fields (name, email, password...) to be missing
    payload[field] = ""

    # we try to submit this user - should return 400 error
    response = client.post("/register", data=payload)
    # 400 - the server cannot or will not process a request because of a client-side error
    assert response.status_code == 400


@pytest.mark.parametrize(
    "invalid_email",
    [
        "not-an-email",
        "alice.example.com",
        "@example.com",
        "alice@",
        "alice@example",
        "alice @example.com",
        "alice@example .com",
        "123",
    ],
)
def test_registration_rejects_invalid_email(
    client: FlaskClient,
    invalid_email: str,
) -> None:
    """Malformed email structures are rejected with HTTP 400."""
    payload = registration_data("Alice")
    payload["email"] = invalid_email

    # checks registration of an invalid email
    response = client.post("/register", data=payload)

    # should return a 400 error code, invalid req
    assert response.status_code == 400


@pytest.mark.parametrize(
    "invalid_username",
    ["ab", "_alice", "Alice Smith", "alice@", "a" * 31],
)
def test_registration_rejects_invalid_username(
    client: FlaskClient,
    invalid_username: str,
) -> None:
    """Malformed usernames outside the public-name contract return HTTP 400."""
    payload = registration_data("Alice")
    payload["username"] = invalid_username

    response = client.post("/register", data=payload)

    assert response.status_code == 400


def test_registration_rejects_incorrect_form_field_names(
    client: FlaskClient,
) -> None:
    """Unknown field names cannot replace required registration fields."""
    response = client.post(
        "/register",
        data={
            "name": "Alice",
            "mail": email_for("Alice"),
            "pass": DEFAULT_PASSWORD,
            "password_again": DEFAULT_PASSWORD,
        },
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("password", "confirmation"),
    [("short", "short"), ("StrongPass123!", "DifferentPass123!")],
)
def test_registration_rejects_invalid_password(
    client: FlaskClient,
    password: str,
    confirmation: str,
) -> None:
    """Short or mismatched registration passwords produce HTTP 400."""
    # we loop over the 4 tuples, and we should return 400 error
    # per each one of them
    # create the user
    payload = registration_data("Alice")
    # write the password
    payload["password"] = password
    # write the confirm_password
    payload["confirm_password"] = confirmation
    # try to register
    response = client.post("/register", data=payload)
    # should return invalid req -> 400 error
    assert response.status_code == 400


def test_login_accepts_correct_credentials(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Correct credentials create a session and redirect to the home page."""
    create_user(app, "Alice")
    # we login Successfuly
    response = client.post(
        "/login",
        data={"email": email_for("Alice"), "password": DEFAULT_PASSWORD},
    )
    # changed the page so -> 302
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    # Successful -> code 200
    assert client.get("/dashboard").status_code == 200


def test_login_rejects_wrong_password(
    app: Flask,
    client: FlaskClient,
) -> None:
    """An incorrect password returns HTTP 401 without creating a session."""
    create_user(app, "Alice")

    response = client.post(
        "/login",
        data={"email": email_for("Alice"), "password": "WrongPassword123!"},
    )
    # we try to login with a wrong password
    # should return 401 Unauthorized ->  lacks valid authentication credentials
    assert response.status_code == 401
    # redirect
    assert client.get("/dashboard").status_code == 302


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "", "password": DEFAULT_PASSWORD},
        {"email": email_for("Alice"), "password": ""},
    ],
)
def test_login_missing_credentials_returns_bad_request(
    client: FlaskClient,
    payload: dict[str, str],
) -> None:
    """Missing login credentials are rejected with HTTP 400."""
    response = client.post("/login", data=payload)
    # check without email with password,
    # with email, without password
    # missing fields so -> 400
    assert response.status_code == 400


def test_login_rejects_incorrect_form_field_names(
    client: FlaskClient,
) -> None:
    """Unknown field names cannot replace the required login credentials."""
    response = client.post(
        "/login",
        data={"mail": email_for("Alice"), "pass": DEFAULT_PASSWORD},
    )

    assert response.status_code == 400


def test_login_rejects_malformed_email_as_unauthorized(
    client: FlaskClient,
) -> None:
    """A malformed but present email cannot authenticate and returns HTTP 401."""
    response = client.post(
        "/login",
        data={"email": "not-an-email", "password": DEFAULT_PASSWORD},
    )

    assert response.status_code == 401


def test_anonymous_dashboard_access_redirects_to_login(
    client: FlaskClient,
) -> None:
    """Anonymous browser access receives the expected HTTP 302 login redirect."""
    # checks a random user is directed to the /dashboard
    response = client.get("/dashboard")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_logout_invalidates_authenticated_session(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Logging out removes access to protected pages for the old session."""
    create_user(app, "Alice")
    client.post(
        "/login",
        data={"email": email_for("Alice"), "password": DEFAULT_PASSWORD},
    )

    logout_response = client.post("/logout")
    protected_response = client.get("/dashboard")

    assert logout_response.status_code == 302
    assert protected_response.status_code == 302
    assert "/login" in protected_response.headers["Location"]
