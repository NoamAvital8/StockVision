"""Cloudflare Turnstile service and registration integration tests."""

from __future__ import annotations

import json
from urllib.error import URLError
from urllib.parse import parse_qs

import pytest
from flask import Flask
from flask.testing import FlaskClient

from website.models import User
from website import auth as auth_module
from website.services import human_verification_service

from .helpers import registration_data


class FakeProviderResponse:
    """Provide a bounded context-manager response for mocked Siteverify calls."""

    def __init__(self, payload: bytes, status: object = 200) -> None:
        """Store response bytes and a controlled HTTP status.

        :param payload: Raw response body returned by ``read``.
        :param status: Mock provider status exposed to the service.
        :return: Nothing.
        """
        self.payload = payload
        self.status = status

    def __enter__(self) -> FakeProviderResponse:
        """Enter the fake provider-response context.

        :return: This fake response instance.
        """
        return self

    def __exit__(self, *args: object) -> None:
        """Exit the fake provider-response context without suppressing errors.

        :param args: Context-manager exception details, when present.
        :return: Nothing.
        """
        return None

    def read(self, limit: int) -> bytes:
        """Return at most the caller's requested number of response bytes.

        :param limit: Maximum bytes requested by the production service.
        :return: Controlled provider bytes truncated to ``limit``.
        """
        return self.payload[:limit]


def configure_turnstile(app: Flask, *, hostname: str = "") -> None:
    """Enable Turnstile with deterministic non-secret test settings.

    :param app: Flask application whose registration protection is configured.
    :param hostname: Optional hostname the provider response must match.
    :return: Nothing.
    """
    app.config.update(
        TURNSTILE_ENABLED=True,
        TURNSTILE_TEST_MODE=False,
        TURNSTILE_SITE_KEY="test-public-site-key",
        TURNSTILE_SECRET_KEY="test-secret-key",
        TURNSTILE_EXPECTED_ACTION="register",
        TURNSTILE_EXPECTED_HOSTNAME=hostname,
        TURNSTILE_TIMEOUT_SECONDS=2,
    )


def provider_payload(**updates: object) -> bytes:
    """Build one valid Siteverify JSON response with optional overrides.

    :param updates: Fields used to replace default successful provider claims.
    :return: UTF-8 JSON bytes suitable for the fake provider response.
    """
    payload: dict[str, object] = {
        "success": True,
        "action": "register",
        "hostname": "stockvision.example",
    }
    payload.update(updates)
    return json.dumps(payload).encode("utf-8")


def install_provider_response(
    monkeypatch: pytest.MonkeyPatch,
    response: FakeProviderResponse,
) -> None:
    """Replace network access with one deterministic provider response.

    :param monkeypatch: Pytest helper replacing the real ``urlopen`` function.
    :param response: Fake response returned for every attempted provider call.
    :return: Nothing.
    """

    def fake_urlopen(*args: object, **kwargs: object) -> FakeProviderResponse:
        """Return the configured fake response without external I/O.

        :param args: Ignored positional request arguments.
        :param kwargs: Ignored keyword request arguments.
        :return: The deterministic response supplied by the test.
        """
        return response

    monkeypatch.setattr(human_verification_service, "urlopen", fake_urlopen)


def test_disabled_turnstile_is_ready_and_skips_untrusted_values(app: Flask) -> None:
    """Disabled local mode performs no token string operations or network I/O.

    :param app: Isolated Flask application fixture.
    :return: Nothing. Assertions cover the explicit disabled behavior.
    """
    app.config["TURNSTILE_ENABLED"] = False

    with app.app_context():
        assert human_verification_service.turnstile_configuration_is_ready()
        assert not human_verification_service.turnstile_settings_are_configured()
        assert human_verification_service.verify_turnstile_token(object()) is None


def test_enabled_turnstile_requires_complete_local_configuration(app: Flask) -> None:
    """Missing enabled keys are reported as a configuration failure.

    :param app: Isolated Flask application fixture.
    :return: Nothing. Assertions verify readiness and the typed exception.
    """
    configure_turnstile(app)
    app.config["TURNSTILE_SECRET_KEY"] = ""

    with app.app_context():
        assert not human_verification_service.turnstile_configuration_is_ready()
        with pytest.raises(
            human_verification_service.HumanVerificationConfigurationError
        ):
            human_verification_service.verify_turnstile_token("browser-token")


def test_successful_verification_posts_bounded_server_side_fields(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Siteverify receives the secret, browser token, IP, timeout, and claims.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper replacing the real Cloudflare request.
    :return: Nothing. Assertions inspect the outbound request and result.
    """
    configure_turnstile(app, hostname="stockvision.example")
    captured: dict[str, object] = {}

    def fake_urlopen(request: object, *, timeout: float) -> FakeProviderResponse:
        """Capture a Siteverify request and return a valid response.

        :param request: Production urllib request object.
        :param timeout: Configured provider timeout.
        :return: Successful fake Siteverify response.
        """
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeProviderResponse(provider_payload())

    monkeypatch.setattr(human_verification_service, "urlopen", fake_urlopen)

    with app.app_context():
        human_verification_service.verify_turnstile_token(
            " browser-token ",
            " 203.0.113.7 ",
        )

    request = captured["request"]
    assert getattr(request, "full_url") == (
        human_verification_service.TURNSTILE_SITEVERIFY_URL
    )
    assert getattr(request, "method") == "POST"
    assert captured["timeout"] == 2.0
    values = parse_qs(getattr(request, "data").decode("ascii"))
    assert values == {
        "secret": ["test-secret-key"],
        "response": ["browser-token"],
        "remoteip": ["203.0.113.7"],
    }


@pytest.mark.parametrize(
    "token",
    [None, object(), "", "   ", "x" * 2049],
)
def test_invalid_tokens_are_rejected_before_network_access(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    token: object,
) -> None:
    """Non-text, empty, and oversized tokens receive a controlled rejection.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper guarding against network access.
    :param token: Invalid browser token under test.
    :return: Nothing. Assertions require the rejection exception.
    """
    configure_turnstile(app)

    def unexpected_urlopen(*args: object, **kwargs: object) -> None:
        """Fail if invalid input reaches the network boundary.

        :param args: Unexpected positional call values.
        :param kwargs: Unexpected keyword call values.
        :return: This helper never returns successfully.
        :raises AssertionError: Always, because no request is expected.
        """
        raise AssertionError("urlopen must not run for invalid input")

    monkeypatch.setattr(
        human_verification_service,
        "urlopen",
        unexpected_urlopen,
    )

    with app.app_context(), pytest.raises(
        human_verification_service.HumanVerificationRejectedError
    ):
        human_verification_service.verify_turnstile_token(token)


@pytest.mark.parametrize(
    ("error_codes", "expected_exception"),
    [
        (
            ["invalid-input-response"],
            human_verification_service.HumanVerificationRejectedError,
        ),
        (
            ["invalid-input-secret"],
            human_verification_service.HumanVerificationConfigurationError,
        ),
        (
            ["internal-error"],
            human_verification_service.HumanVerificationUnavailableError,
        ),
        (
            "invalid-error-shape",
            human_verification_service.HumanVerificationRejectedError,
        ),
    ],
)
def test_provider_failure_codes_are_classified(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    error_codes: object,
    expected_exception: type[Exception],
) -> None:
    """Provider failures map to visitor, configuration, or availability errors.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper replacing the real provider.
    :param error_codes: Controlled Cloudflare ``error-codes`` value.
    :param expected_exception: Typed exception required for the failure class.
    :return: Nothing. Assertions verify exact error classification.
    """
    configure_turnstile(app)
    install_provider_response(
        monkeypatch,
        FakeProviderResponse(
            provider_payload(success=False, **{"error-codes": error_codes})
        ),
    )

    with app.app_context(), pytest.raises(expected_exception):
        human_verification_service.verify_turnstile_token("browser-token")


@pytest.mark.parametrize(
    ("raw_payload", "status"),
    [
        (b"not-json", 200),
        (b"[]", 200),
        (provider_payload(), 502),
        (provider_payload(), "200"),
        (
            b"x"
            * (human_verification_service.MAX_PROVIDER_RESPONSE_BYTES + 1),
            200,
        ),
    ],
    ids=[
        "invalid-json",
        "non-object-json",
        "non-200-status",
        "non-integer-status",
        "oversized-response",
    ],
)
def test_malformed_provider_responses_are_fail_closed(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    raw_payload: bytes,
    status: object,
) -> None:
    """Malformed, oversized, and non-200 responses become availability errors.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper replacing the real provider.
    :param raw_payload: Malformed or oversized provider response bytes.
    :param status: Controlled provider HTTP status value.
    :return: Nothing. Assertions require fail-closed classification.
    """
    configure_turnstile(app)
    install_provider_response(
        monkeypatch,
        FakeProviderResponse(raw_payload, status=status),
    )

    with app.app_context(), pytest.raises(
        human_verification_service.HumanVerificationUnavailableError
    ):
        human_verification_service.verify_turnstile_token("browser-token")


def test_provider_network_failure_is_fail_closed(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider connection failure does not permit account creation.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper forcing a URL error.
    :return: Nothing. Assertions require an availability exception.
    """
    configure_turnstile(app)

    def raise_url_error(*args: object, **kwargs: object) -> None:
        """Simulate an unavailable Siteverify endpoint.

        :param args: Ignored positional request arguments.
        :param kwargs: Ignored keyword request arguments.
        :return: This helper never returns successfully.
        :raises URLError: Always, to simulate network failure.
        """
        raise URLError("provider unavailable")

    monkeypatch.setattr(human_verification_service, "urlopen", raise_url_error)

    with app.app_context(), pytest.raises(
        human_verification_service.HumanVerificationUnavailableError
    ):
        human_verification_service.verify_turnstile_token("browser-token")


@pytest.mark.parametrize(
    ("hostname", "payload"),
    [
        ("", provider_payload(action="different-action")),
        ("stockvision.example", provider_payload(hostname="evil.example")),
        ("stockvision.example", provider_payload(hostname=123)),
    ],
)
def test_verified_action_and_hostname_must_match(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    hostname: str,
    payload: bytes,
) -> None:
    """A valid token cannot be replayed for another action or hostname.

    :param app: Isolated Flask application fixture.
    :param monkeypatch: Pytest helper replacing the real provider.
    :param hostname: Optional configured hostname claim.
    :param payload: Provider response containing mismatched claims.
    :return: Nothing. Assertions require a visitor rejection.
    """
    configure_turnstile(app, hostname=hostname)
    install_provider_response(
        monkeypatch,
        FakeProviderResponse(payload),
    )

    with app.app_context(), pytest.raises(
        human_verification_service.HumanVerificationRejectedError
    ):
        human_verification_service.verify_turnstile_token("browser-token")


def test_registration_page_renders_public_widget_and_restrictive_csp(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Enabled registration exposes only the site key and required CSP hosts.

    :param app: Isolated Flask application fixture.
    :param client: Flask client used to request registration.
    :return: Nothing. Assertions verify HTML secrecy and CSP allowances.
    """
    configure_turnstile(app)

    response = client.get("/register")
    html = response.get_data(as_text=True)
    csp = response.headers["Content-Security-Policy"]

    assert response.status_code == 200
    assert "https://challenges.cloudflare.com/turnstile/v0/api.js" in html
    assert 'data-sitekey="test-public-site-key"' in html
    assert 'data-action="register"' in html
    assert 'data-appearance="always"' in html
    assert 'data-callback="stockvisionTurnstileSuccess"' in html
    assert 'data-error-callback="stockvisionTurnstileError"' in html
    assert 'data-expired-callback="stockvisionTurnstileExpired"' in html
    assert 'data-timeout-callback="stockvisionTurnstileTimeout"' in html
    assert "/static/js/register_turnstile.js" in html
    assert 'id="human-check-status"' in html
    assert 'disabled aria-disabled="true"' in html
    assert "test-secret-key" not in html
    assert "script-src 'self' 'unsafe-inline' https://challenges.cloudflare.com" in csp
    assert "frame-src 'self' https://challenges.cloudflare.com" in csp


def test_turnstile_client_script_gates_submission_and_handles_failures(
    client: FlaskClient,
) -> None:
    """The local controller exposes every widget callback and submit guard."""
    response = client.get("/static/js/register_turnstile.js")
    script = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "stockvisionTurnstileSuccess" in script
    assert "stockvisionTurnstileError" in script
    assert "stockvisionTurnstileExpired" in script
    assert "stockvisionTurnstileTimeout" in script
    assert 'form.addEventListener("submit"' in script
    assert "event.preventDefault()" in script
    assert 'input[name="cf-turnstile-response"]' in script


def test_misconfigured_turnstile_disables_registration_submission(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Enabled verification without keys cannot render or submit a widget."""
    app.config.update(
        TURNSTILE_ENABLED=True,
        TURNSTILE_TEST_MODE=False,
        TURNSTILE_SITE_KEY="",
        TURNSTILE_SECRET_KEY="",
    )

    response = client.get("/register")
    html = response.get_data(as_text=True)
    submit_tag = html.split('id="registration-submit"', 1)[1].split(
        "</button>", 1
    )[0]

    assert response.status_code == 200
    assert "בדיקת האבטחה אינה זמינה כרגע" in html
    assert "https://challenges.cloudflare.com/turnstile/v0/api.js" not in html
    assert "/static/js/register_turnstile.js" not in html
    assert "disabled" in submit_tag


def test_disabled_turnstile_leaves_registration_submit_available(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Explicitly disabled local verification does not leave a disabled form."""
    app.config["TURNSTILE_ENABLED"] = False

    response = client.get("/register")
    html = response.get_data(as_text=True)
    submit_tag = html.split('id="registration-submit"', 1)[1].split(
        "</button>", 1
    )[0]

    assert response.status_code == 200
    assert "cf-turnstile" not in html
    assert "/static/js/register_turnstile.js" not in html
    assert "disabled" not in submit_tag


def test_official_dummy_keys_require_explicit_test_mode(app: Flask) -> None:
    """Cloudflare dummy credentials cannot accidentally reach production.

    :param app: Isolated Flask application fixture.
    :return: Nothing. Assertions require explicit development authorization.
    """
    app.config.update(
        TURNSTILE_ENABLED=True,
        TURNSTILE_TEST_MODE=False,
        TURNSTILE_SITE_KEY="1x00000000000000000000AA",
        TURNSTILE_SECRET_KEY="1x0000000000000000000000000000000AA",
        TURNSTILE_EXPECTED_ACTION="register",
        TURNSTILE_EXPECTED_HOSTNAME="",
        TURNSTILE_TIMEOUT_SECONDS=2,
    )

    with app.app_context(), pytest.raises(
        human_verification_service.HumanVerificationConfigurationError
    ):
        human_verification_service.verify_turnstile_token("dummy-token")

    app.config["TURNSTILE_TEST_MODE"] = True
    with app.app_context():
        assert human_verification_service.turnstile_configuration_is_ready()


def test_official_dummy_mode_accepts_cloudflare_test_claims(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Official dummy success claims do not use production action or hostname.

    Cloudflare documents the dummy response as ``action: test`` and
    ``hostname: localhost``. Explicit test mode with a validated official pair
    accepts that response, while the existing production-mode tests continue
    to require the configured action and hostname.
    """
    app.config.update(
        TURNSTILE_ENABLED=True,
        TURNSTILE_TEST_MODE=True,
        TURNSTILE_SITE_KEY="1x00000000000000000000AA",
        TURNSTILE_SECRET_KEY="1x0000000000000000000000000000000AA",
        TURNSTILE_EXPECTED_ACTION="register",
        TURNSTILE_EXPECTED_HOSTNAME="stockvision.example",
        TURNSTILE_TIMEOUT_SECONDS=2,
    )
    install_provider_response(
        monkeypatch,
        FakeProviderResponse(
            provider_payload(action="test", hostname="localhost")
        ),
    )

    with app.app_context():
        human_verification_service.verify_turnstile_token(
            "XXXX.DUMMY.TOKEN.XXXX",
            "127.0.0.1",
        )


def test_turnstile_test_mode_rejects_non_dummy_credentials(app: Flask) -> None:
    """Explicit dummy mode accepts only Cloudflare's documented test keys.

    :param app: Isolated Flask application fixture.
    :return: Nothing. Assertions prevent mixing production and dummy settings.
    """
    configure_turnstile(app)
    app.config["TURNSTILE_TEST_MODE"] = True

    with app.app_context():
        assert not human_verification_service.turnstile_configuration_is_ready()


def test_successful_registration_requires_server_verified_token(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A server-accepted token permits exactly the normal registration flow.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting registration.
    :param monkeypatch: Pytest helper returning a successful provider response.
    :return: Nothing. Assertions verify redirect and persisted user.
    """
    configure_turnstile(app)
    app.config["EMAIL_VERIFICATION_REQUIRED"] = False
    install_provider_response(
        monkeypatch,
        FakeProviderResponse(provider_payload()),
    )
    payload = registration_data("TurnstileUser")
    payload["cf-turnstile-response"] = "browser-token"

    response = client.post(
        "/register",
        data=payload,
        environ_overrides={"REMOTE_ADDR": "203.0.113.9"},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")
    with app.app_context():
        assert User.query.filter_by(username="TurnstileUser").count() == 1


def test_human_check_runs_before_verification_email_is_queued(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registration verifies humanity before queuing an ownership email.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting the registration form.
    :param monkeypatch: Pytest helper recording verification and queue order.
    :return: Nothing. Assertions cover order and successful persistence.
    """
    configure_turnstile(app)
    app.config["EMAIL_VERIFICATION_REQUIRED"] = True
    events: list[str] = []

    def accept_human_check(*args: object, **kwargs: object) -> None:
        """Record successful server-side human verification.

        :param args: Verification call values, intentionally unused.
        :param kwargs: Verification keyword values, intentionally unused.
        :return: Nothing.
        """
        events.append("human-verified")

    def queue_email(email: object, purpose: object) -> bool:
        """Record email dispatch and require prior human verification.

        :param email: Destination account email.
        :param purpose: Account-email purpose identifier.
        :return: ``True`` to model a successful queue operation.
        """
        assert isinstance(email, str)
        assert purpose
        assert events == ["human-verified"]
        events.append("email-queued")
        return True

    monkeypatch.setattr(
        human_verification_service,
        "verify_turnstile_token",
        accept_human_check,
    )
    monkeypatch.setattr(auth_module, "_email_delivery_unavailable", lambda: False)
    monkeypatch.setattr(auth_module, "_enqueue_account_email", queue_email)
    payload = registration_data("HumanBeforeEmail")
    payload["cf-turnstile-response"] = "browser-token"

    response = client.post("/register", data=payload)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login")
    assert events == ["human-verified", "email-queued"]


def test_rejected_human_check_never_queues_verification_email(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing CAPTCHA response blocks both persistence and email dispatch.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting the registration form.
    :param monkeypatch: Pytest helper that fails on unexpected email dispatch.
    :return: Nothing. Assertions cover the defined HTTP 400 rejection path.
    """
    configure_turnstile(app)
    app.config["EMAIL_VERIFICATION_REQUIRED"] = True
    monkeypatch.setattr(auth_module, "_email_delivery_unavailable", lambda: False)

    def unexpected_queue(*args: object, **kwargs: object) -> bool:
        """Fail if an unverified registration reaches email dispatch.

        :param args: Unexpected queue values.
        :param kwargs: Unexpected queue keyword values.
        :return: This helper never returns successfully.
        :raises AssertionError: Always, because queuing is forbidden here.
        """
        raise AssertionError("verification email must not be queued")

    monkeypatch.setattr(auth_module, "_enqueue_account_email", unexpected_queue)
    payload = registration_data("BotBeforeEmail")

    response = client.post("/register", data=payload)

    assert response.status_code == 400
    with app.app_context():
        assert User.query.filter_by(username="BotBeforeEmail").count() == 0


def test_rejected_registration_token_returns_400_without_creating_user(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing or rejected human proof returns HTTP 400 and no user record.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting registration.
    :param monkeypatch: Pytest helper guarding against unnecessary I/O.
    :return: Nothing. Assertions verify status and absent user.
    """
    configure_turnstile(app)
    payload = registration_data("RejectedHuman")

    response = client.post("/register", data=payload)

    assert response.status_code == 400
    with app.app_context():
        assert User.query.filter_by(username="RejectedHuman").count() == 0


@pytest.mark.parametrize(
    "service_exception",
    [
        human_verification_service.HumanVerificationConfigurationError(
            "bad configuration"
        ),
        human_verification_service.HumanVerificationUnavailableError(
            "provider unavailable"
        ),
    ],
)
def test_registration_service_failure_returns_retryable_503(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
    service_exception: Exception,
) -> None:
    """Configuration and provider failures return HTTP 503 with Retry-After.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting registration.
    :param monkeypatch: Pytest helper raising a controlled service failure.
    :param service_exception: Failure class under test.
    :return: Nothing. Assertions verify fail-closed status and persistence.
    """
    configure_turnstile(app)

    def raise_service_error(*args: object, **kwargs: object) -> None:
        """Raise the selected controlled verification failure.

        :param args: Ignored verification arguments.
        :param kwargs: Ignored verification keyword arguments.
        :return: This helper never returns successfully.
        :raises Exception: Always raises the parameterized controlled error.
        """
        raise service_exception

    monkeypatch.setattr(
        human_verification_service,
        "verify_turnstile_token",
        raise_service_error,
    )
    payload = registration_data("UnavailableHuman")
    payload["cf-turnstile-response"] = "browser-token"

    response = client.post("/register", data=payload)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    with app.app_context():
        assert User.query.filter_by(username="UnavailableHuman").count() == 0


def test_invalid_registration_form_is_checked_before_provider(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local validation rejects malformed forms without spending a check.

    :param app: Isolated Flask application fixture.
    :param client: Flask client submitting registration.
    :param monkeypatch: Pytest helper proving provider verification is skipped.
    :return: Nothing. Assertions require an HTTP 400 response.
    """
    configure_turnstile(app)

    def unexpected_verification(*args: object, **kwargs: object) -> None:
        """Fail if a malformed local form reaches provider verification.

        :param args: Unexpected verification arguments.
        :param kwargs: Unexpected verification keyword arguments.
        :return: This helper never returns successfully.
        :raises AssertionError: Always, because no provider call is expected.
        """
        raise AssertionError("provider must not run before local validation")

    monkeypatch.setattr(
        human_verification_service,
        "verify_turnstile_token",
        unexpected_verification,
    )
    payload = registration_data("InvalidBeforeProvider")
    payload["password"] = "short"
    payload["confirm_password"] = "short"

    response = client.post("/register", data=payload)

    assert response.status_code == 400


def test_readiness_reports_turnstile_mode_and_misconfiguration(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Readiness exposes enabled state and fails for incomplete local settings.

    :param app: Isolated Flask application fixture.
    :param client: Flask client requesting the readiness endpoint.
    :return: Nothing. Assertions cover healthy and misconfigured modes.
    """
    configure_turnstile(app)

    healthy_response = client.get("/status")
    healthy_payload = healthy_response.get_json()
    assert healthy_response.status_code == 200
    assert healthy_payload["human_verification"] == {
        "configured": True,
        "health": "healthy",
        "provider": "cloudflare_turnstile",
        "ready": True,
        "required": True,
    }

    app.config["TURNSTILE_SECRET_KEY"] = ""
    failed_response = client.get("/status")
    failed_payload = failed_response.get_json()
    assert failed_response.status_code == 503
    assert failed_response.headers["Retry-After"] == "5"
    assert failed_payload["status"] == "ERROR"
    assert failed_payload["ready"] is False
    assert failed_payload["human_verification"]["configured"] is False
    assert failed_payload["human_verification"]["health"] == (
        "configuration_error"
    )
