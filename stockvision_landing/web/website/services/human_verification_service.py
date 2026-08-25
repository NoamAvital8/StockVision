"""Cloudflare Turnstile verification for automated-registration resistance."""

from __future__ import annotations

import json
from dataclasses import dataclass
from json import JSONDecodeError
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from flask import current_app


TURNSTILE_SITEVERIFY_URL = (
    "https://challenges.cloudflare.com/turnstile/v0/siteverify"
)
MAX_TURNSTILE_TOKEN_LENGTH = 2048
MAX_PROVIDER_RESPONSE_BYTES = 64 * 1024
CONFIGURATION_ERROR_CODES = {
    "missing-input-secret",
    "invalid-input-secret",
}
TRANSIENT_ERROR_CODES = {"internal-error"}
TURNSTILE_TEST_SITE_KEYS = {
    "1x00000000000000000000AA",
    "2x00000000000000000000AB",
    "1x00000000000000000000BB",
    "2x00000000000000000000BB",
    "3x00000000000000000000FF",
}
TURNSTILE_TEST_SECRET_KEYS = {
    "1x0000000000000000000000000000000AA",
    "2x0000000000000000000000000000000AA",
    "3x0000000000000000000000000000000AA",
}


class HumanVerificationConfigurationError(RuntimeError):
    """Raised when enabled Turnstile settings are missing or malformed."""


class HumanVerificationRejectedError(ValueError):
    """Raised when a visitor did not supply an accepted human-check token."""


class HumanVerificationUnavailableError(RuntimeError):
    """Raised when Cloudflare cannot provide a trustworthy verification result."""


@dataclass(frozen=True)
class TurnstileSettings:
    """Validated settings needed for one Turnstile Siteverify request."""

    secret_key: str
    timeout_seconds: float
    expected_action: str
    expected_hostname: str
    test_mode: bool


def turnstile_is_enabled() -> bool:
    """Return whether registration requires Cloudflare Turnstile.

    :return: ``True`` when the configured value enables human verification.
    """
    configured = current_app.config.get("TURNSTILE_ENABLED", False)
    if isinstance(configured, str):
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return bool(configured)


def turnstile_test_mode_is_enabled() -> bool:
    """Return whether official Cloudflare dummy keys may be used locally.

    :return: ``True`` only when the explicit development/test flag is enabled.
    """
    configured = current_app.config.get("TURNSTILE_TEST_MODE", False)
    if isinstance(configured, str):
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return bool(configured)


def turnstile_site_key() -> str:
    """Return the public Turnstile site key used by the registration widget.

    :return: Trimmed public site key, or an empty string for invalid/missing data.
    """
    configured = current_app.config.get("TURNSTILE_SITE_KEY", "")
    if not isinstance(configured, str):
        return ""
    return configured.strip()


def turnstile_expected_action() -> str:
    """Return the public action bound to a registration verification.

    :return: Trimmed action name, or an empty string for invalid settings.
    """
    configured = current_app.config.get(
        "TURNSTILE_EXPECTED_ACTION",
        "register",
    )
    if not isinstance(configured, str):
        return ""
    return configured.strip()


def turnstile_configuration_is_ready() -> bool:
    """Return whether disabled or enabled Turnstile has valid local settings.

    :return: ``True`` when verification is disabled or all enabled settings pass
        local validation; otherwise ``False``.
    """
    if not turnstile_is_enabled():
        return True
    return turnstile_settings_are_configured()


def turnstile_settings_are_configured() -> bool:
    """Return whether all Turnstile keys and claim settings are locally valid.

    Unlike readiness, this reports missing settings even when the feature is
    intentionally disabled, allowing status output to distinguish ``optional``
    from an enabled and healthy configuration.

    :return: ``True`` when every setting needed by Siteverify is valid.
    """
    try:
        _turnstile_settings()
    except HumanVerificationConfigurationError:
        return False
    return True


def verify_turnstile_token(
    response_token: object,
    remote_ip: object | None = None,
) -> None:
    """Validate one registration challenge with Cloudflare Siteverify.

    The response token is type-checked and bounded before any string operation
    or network request. A production result is also bound to the configured
    registration action and, when supplied, the expected hostname. Explicit
    official-dummy test mode accepts Cloudflare's documented test claims.

    :param response_token: Browser-produced ``cf-turnstile-response`` value.
    :param remote_ip: Optional originating client IP sent as an extra signal.
    :return: Nothing after Cloudflare accepts the token and configured claims.
    :raises HumanVerificationConfigurationError: If enabled settings are invalid
        or Cloudflare reports an invalid secret.
    :raises HumanVerificationRejectedError: If the token or verified claims are
        missing, malformed, expired, duplicated, or rejected.
    :raises HumanVerificationUnavailableError: If Siteverify times out, returns
        an invalid response, or reports an internal provider failure.
    """
    if not turnstile_is_enabled():
        return
    if not isinstance(response_token, str):
        raise HumanVerificationRejectedError(
            "The human-verification response must be text."
        )
    normalized_token = response_token.strip()
    if not normalized_token:
        raise HumanVerificationRejectedError(
            "A human-verification response is required."
        )
    if len(normalized_token) > MAX_TURNSTILE_TOKEN_LENGTH:
        raise HumanVerificationRejectedError(
            "The human-verification response is too long."
        )

    normalized_ip = ""
    if remote_ip is not None:
        if not isinstance(remote_ip, str):
            raise HumanVerificationRejectedError(
                "The human-verification client address must be text."
            )
        normalized_ip = remote_ip.strip()

    settings = _turnstile_settings()
    request_values = {
        "secret": settings.secret_key,
        "response": normalized_token,
    }
    if normalized_ip:
        request_values["remoteip"] = normalized_ip
    request_data = urlencode(request_values).encode("ascii")
    provider_request = Request(
        TURNSTILE_SITEVERIFY_URL,
        data=request_data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urlopen(
            provider_request,
            timeout=settings.timeout_seconds,
        ) as provider_response:
            raw_status_code = getattr(provider_response, "status", 200)
            if not isinstance(raw_status_code, int):
                raise HumanVerificationUnavailableError(
                    "The human-verification provider returned an invalid status."
                )
            status_code = raw_status_code
            raw_payload = provider_response.read(
                MAX_PROVIDER_RESPONSE_BYTES + 1
            )
    except (OSError, TimeoutError, URLError) as exc:
        raise HumanVerificationUnavailableError(
            "The human-verification provider is unavailable."
        ) from exc

    if status_code != 200 or len(raw_payload) > MAX_PROVIDER_RESPONSE_BYTES:
        raise HumanVerificationUnavailableError(
            "The human-verification provider returned an invalid response."
        )
    try:
        payload = json.loads(raw_payload.decode("utf-8"))
    except (JSONDecodeError, UnicodeDecodeError) as exc:
        raise HumanVerificationUnavailableError(
            "The human-verification provider returned invalid JSON."
        ) from exc
    if not isinstance(payload, dict):
        raise HumanVerificationUnavailableError(
            "The human-verification provider returned an invalid payload."
        )

    if payload.get("success") is not True:
        _raise_failed_verification(payload.get("error-codes"))

    # Cloudflare's official dummy validation response deliberately uses test
    # claims (currently ``action: test`` and ``hostname: localhost``), not the
    # production widget's configured claims. The key-pair validation below
    # makes this bypass available only in explicit test mode with official
    # dummy credentials. Real credentials always retain action and optional
    # hostname binding.
    if not settings.test_mode:
        verified_action = payload.get("action")
        if (
            not isinstance(verified_action, str)
            or verified_action != settings.expected_action
        ):
            raise HumanVerificationRejectedError(
                "The human-verification action does not match registration."
            )
        if settings.expected_hostname:
            verified_hostname = payload.get("hostname")
            if (
                not isinstance(verified_hostname, str)
                or verified_hostname.casefold()
                != settings.expected_hostname.casefold()
            ):
                raise HumanVerificationRejectedError(
                    "The human-verification hostname is not accepted."
                )


def _turnstile_settings() -> TurnstileSettings:
    """Read and validate enabled Turnstile application settings.

    :return: Typed secret, timeout, action, and optional hostname settings.
    :raises HumanVerificationConfigurationError: If a required value is absent,
        has the wrong type, or falls outside its accepted range.
    """
    site_key = turnstile_site_key()
    secret_value = current_app.config.get("TURNSTILE_SECRET_KEY", "")
    action_value = current_app.config.get("TURNSTILE_EXPECTED_ACTION", "register")
    hostname_value = current_app.config.get(
        "TURNSTILE_EXPECTED_HOSTNAME",
        "",
    )
    timeout_value = current_app.config.get("TURNSTILE_TIMEOUT_SECONDS", 5)

    if not site_key:
        raise HumanVerificationConfigurationError(
            "TURNSTILE_SITE_KEY is required when Turnstile is enabled."
        )
    if not isinstance(secret_value, str) or not secret_value.strip():
        raise HumanVerificationConfigurationError(
            "TURNSTILE_SECRET_KEY is required when Turnstile is enabled."
        )
    if not isinstance(action_value, str) or not action_value.strip():
        raise HumanVerificationConfigurationError(
            "TURNSTILE_EXPECTED_ACTION must be non-empty text."
        )
    if not isinstance(hostname_value, str):
        raise HumanVerificationConfigurationError(
            "TURNSTILE_EXPECTED_HOSTNAME must be text."
        )
    try:
        timeout_seconds = float(timeout_value)
    except (TypeError, ValueError) as exc:
        raise HumanVerificationConfigurationError(
            "TURNSTILE_TIMEOUT_SECONDS must be numeric."
        ) from exc
    if not 0 < timeout_seconds <= 30:
        raise HumanVerificationConfigurationError(
            "TURNSTILE_TIMEOUT_SECONDS must be between 0 and 30."
        )
    normalized_secret = secret_value.strip()
    uses_test_key = (
        site_key in TURNSTILE_TEST_SITE_KEYS
        or normalized_secret in TURNSTILE_TEST_SECRET_KEYS
    )
    if uses_test_key and not turnstile_test_mode_is_enabled():
        raise HumanVerificationConfigurationError(
            "Official Turnstile test keys require TURNSTILE_TEST_MODE."
        )
    if (
        turnstile_test_mode_is_enabled()
        and not (
            site_key in TURNSTILE_TEST_SITE_KEYS
            and normalized_secret in TURNSTILE_TEST_SECRET_KEYS
        )
    ):
        raise HumanVerificationConfigurationError(
            "TURNSTILE_TEST_MODE requires an official test key pair."
        )
    return TurnstileSettings(
        secret_key=normalized_secret,
        timeout_seconds=timeout_seconds,
        expected_action=action_value.strip(),
        expected_hostname=hostname_value.strip(),
        test_mode=turnstile_test_mode_is_enabled(),
    )


def _raise_failed_verification(error_codes: object) -> None:
    """Translate Cloudflare failure codes into controlled application errors.

    :param error_codes: Provider ``error-codes`` value from a failed response.
    :return: This function never returns; it raises a classified error.
    :raises HumanVerificationConfigurationError: For invalid secret settings.
    :raises HumanVerificationUnavailableError: For transient provider failures.
    :raises HumanVerificationRejectedError: For visitor-token failures.
    """
    normalized_codes: set[str] = set()
    if isinstance(error_codes, list):
        normalized_codes = {
            code.strip()
            for code in error_codes
            if isinstance(code, str) and code.strip()
        }
    if normalized_codes & CONFIGURATION_ERROR_CODES:
        raise HumanVerificationConfigurationError(
            "Cloudflare rejected the configured Turnstile secret."
        )
    if normalized_codes & TRANSIENT_ERROR_CODES:
        raise HumanVerificationUnavailableError(
            "Cloudflare could not complete human verification."
        )
    raise HumanVerificationRejectedError(
        "Cloudflare rejected the human-verification response."
    )
