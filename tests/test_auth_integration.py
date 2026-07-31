from __future__ import annotations

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy import func

from website.models import User

from .helpers import DEFAULT_PASSWORD, create_user, email_for, registration_data


def test_registration_creates_hashed_authenticated_user(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A valid registration creates a hashed account and signs the user in."""
    response = client.post("/register", data=registration_data("Alice"))

    # 302 - redirect error code, because we redirect to a different page
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    with app.app_context():
        user = User.query.filter_by(email=email_for("Alice")).one()
        # we didn't write a password so it used the default password
        # here we check it hashed it
        assert user.password_hash != DEFAULT_PASSWORD
        # here we check that the hashed password was stored
        assert user.check_password(DEFAULT_PASSWORD)
    assert client.get("/dashboard").status_code == 200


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
