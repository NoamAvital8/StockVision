from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy import text

from website import create_app, db
from website.services.account_email_dispatcher import (
    AccountEmailHealth,
    classify_account_email_health,
)
from website.services.live_prediction_service import (
    LivePredictionHealth,
    classify_live_prediction_health,
)


class StubLivePredictionService:
    """Return a controlled service snapshot to health endpoint tests."""

    def __init__(self, status: Mapping[str, object]) -> None:
        """Store one prediction-service status snapshot.

        Args:
            status: Runtime fields that the readiness endpoint should classify.

        Returns:
            None.
        """
        self._status = dict(status)

    def status_snapshot(self) -> dict[str, object]:
        """Return a detached copy of the configured test status.

        Args:
            None.

        Returns:
            A copy of the controlled prediction-service status.
        """
        return dict(self._status)


def install_prediction_status(app, *, enabled: bool, **status: object) -> None:
    """Install a controlled prediction status in one Flask test application.

    Args:
        app: Flask application whose readiness route will be exercised.
        enabled: Whether the application requires live predictions.
        **status: Prediction-service status fields returned by the test stub.

    Returns:
        None.
    """
    app.config["LIVE_PREDICTIONS_ENABLED"] = enabled
    app.extensions["live_prediction_service"] = StubLivePredictionService(status)


def test_health_classifier_is_typed_and_treats_disabled_mode_as_ready() -> None:
    """Verify the pure classifier explicitly accepts disabled operation.

    Args:
        None.

    Returns:
        None.
    """
    result = classify_live_prediction_health(
        False,
        {"phase": "error", "initialized": False, "worker_alive": False},
    )

    assert isinstance(result, LivePredictionHealth)
    assert result == LivePredictionHealth("OK", True, "disabled", 200)


def test_account_email_health_requires_configuration_and_a_live_worker() -> None:
    """Require both secure SMTP settings and a worker in verified-email mode.

    Args:
        None.

    Returns:
        None. Assertions cover optional, healthy, and failed email readiness.
    """
    assert classify_account_email_health(False, False, False) == (
        AccountEmailHealth(ready=True, health="optional")
    )
    assert classify_account_email_health(True, True, True) == (
        AccountEmailHealth(ready=True, health="healthy")
    )
    assert classify_account_email_health(True, False, True) == (
        AccountEmailHealth(ready=False, health="unhealthy")
    )
    assert classify_account_email_health(True, True, False) == (
        AccountEmailHealth(ready=False, health="unhealthy")
    )


def test_real_service_snapshot_exposes_worker_liveness(app) -> None:
    """Verify the production snapshot calculates background-thread liveness.

    Args:
        app: Isolated Flask application fixture with live predictions disabled.

    Returns:
        None.
    """
    service = app.extensions["live_prediction_service"]

    snapshot = service.status_snapshot()

    assert snapshot["worker_alive"] is False


def test_disabled_status_is_explicitly_ready_and_uncached(app, client) -> None:
    """Verify intentional web-only mode is clear and remains ready.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=False,
        phase="not_started",
        initialized=False,
        worker_alive=False,
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert "Retry-After" not in response.headers
    assert payload["status"] == "OK"
    assert payload["ready"] is True
    assert payload["database"] == {"health": "healthy", "ready": True}
    assert payload["account_email"]["health"] == "optional"
    assert payload["human_verification"] == {
        "configured": False,
        "health": "optional",
        "provider": "cloudflare_turnstile",
        "ready": True,
        "required": False,
    }
    assert payload["forum_video_antivirus"] == {
        "configured": False,
        "health": "optional",
        "provider": "clamav",
        "ready": True,
        "required": False,
    }
    assert payload["live_predictions"]["enabled"] is False
    assert payload["live_predictions"]["health"] == "disabled"
    assert payload["live_predictions"]["phase"] == "disabled"


@pytest.mark.parametrize(
    "required_flag",
    ("FORUM_MEDIA_VIRUS_SCAN_REQUIRED", "FORUM_VIDEO_VIRUS_SCAN_REQUIRED"),
)
def test_required_unconfigured_video_scanner_blocks_readiness(
    app,
    client,
    required_flag: str,
) -> None:
    """Production-required malware scanning fails closed without a daemon."""
    app.config.update(
        **{required_flag: True},
        CLAMAV_HOST="",
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 503
    assert payload["ready"] is False
    assert payload["forum_video_antivirus"] == {
        "configured": False,
        "health": "configuration_error",
        "provider": "clamav",
        "ready": False,
        "required": True,
    }


@pytest.mark.parametrize("phase", ["not_started", "starting", "loading_models", "warming"])
def test_enabled_startup_phases_are_not_ready(app, client, phase: str) -> None:
    """Verify each active startup phase reports STARTING with HTTP 503.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.
        phase: Prediction-service startup phase under test.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=True,
        phase=phase,
        initialized=False,
        worker_alive=True,
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Retry-After"] == "5"
    assert payload["status"] == "STARTING"
    assert payload["ready"] is False
    assert payload["live_predictions"]["enabled"] is True
    assert payload["live_predictions"]["health"] == "starting"
    assert payload["live_predictions"]["worker_alive"] is True


@pytest.mark.parametrize("phase", ["ready", "running"])
def test_enabled_initialized_worker_is_ready(app, client, phase: str) -> None:
    """Verify waiting and active-cycle phases remain ready after initialization.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.
        phase: Operational prediction-service phase under test.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=True,
        phase=phase,
        initialized=True,
        worker_alive=True,
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["status"] == "OK"
    assert payload["ready"] is True
    assert payload["live_predictions"]["health"] == "healthy"


def test_enabled_error_is_unhealthy_even_when_worker_has_not_exited(app, client) -> None:
    """Verify an error phase cannot be hidden by a briefly live thread.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=True,
        phase="error",
        initialized=False,
        worker_alive=True,
        message="RuntimeError: prediction cycle failed",
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 503
    assert payload["status"] == "ERROR"
    assert payload["ready"] is False
    assert payload["live_predictions"]["health"] == "unhealthy"


def test_dead_enabled_worker_is_unhealthy_despite_stale_ready_phase(app, client) -> None:
    """Verify a terminated worker cannot retain a healthy ready report.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=True,
        phase="ready",
        initialized=True,
        worker_alive=False,
    )

    response = client.get("/status")
    payload = response.get_json()

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert payload["status"] == "ERROR"
    assert payload["ready"] is False
    assert payload["live_predictions"]["worker_alive"] is False
    assert payload["live_predictions"]["health"] == "unhealthy"


def test_liveness_is_alive_independently_of_prediction_failure(app, client) -> None:
    """Verify process liveness does not depend on prediction readiness.

    Args:
        app: Isolated Flask application fixture.
        client: Flask test client fixture.

    Returns:
        None.
    """
    install_prediction_status(
        app,
        enabled=True,
        phase="error",
        initialized=False,
        worker_alive=False,
    )

    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ALIVE", "version": "1.2"}
    assert response.headers["Cache-Control"] == "no-store"
    assert "Retry-After" not in response.headers


def test_missing_runtime_schema_makes_readiness_fail(tmp_path: Path) -> None:
    """Report HTTP 503 when the SQLite file disappears after application start.

    Args:
        tmp_path: Isolated directory containing the disposable runtime database.

    Returns:
        None. The moved database cannot leave readiness falsely healthy.
    """
    database_path = tmp_path / "runtime.db"
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
        }
    )
    with application.app_context():
        db.session.remove()
        db.engine.dispose()
    database_path.replace(tmp_path / "runtime-moved.db")

    response = application.test_client().get("/status")
    payload = response.get_json()

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert payload["status"] == "ERROR"
    assert payload["ready"] is False
    assert payload["database"] == {"health": "unhealthy", "ready": False}


def test_missing_forum_dislike_table_makes_readiness_fail(tmp_path: Path) -> None:
    """Treat a missing reaction table as an incomplete runtime schema.

    :param tmp_path: Isolated directory containing the disposable database.
    :return: Nothing. Assertions verify readiness returns a controlled 503.
    """
    database_path = tmp_path / "missing-dislike-table.db"
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
        }
    )
    with application.app_context():
        db.session.execute(text("DROP TABLE forum_post_dislike"))
        db.session.commit()

    response = application.test_client().get("/status")

    assert response.status_code == 503
    assert response.get_json()["database"] == {
        "health": "unhealthy",
        "ready": False,
    }


def test_required_account_email_worker_is_part_of_readiness(
    tmp_path: Path,
) -> None:
    """Expose a stopped verification-email worker as an unhealthy dependency.

    Args:
        tmp_path: Isolated directory containing the disposable runtime database.

    Returns:
        None. Readiness changes from 200 to 503 after the worker is stopped.
    """
    database_path = tmp_path / "email-runtime.db"
    application = create_app(
        {
            "TESTING": False,
            "SECRET_KEY": "email-health-test-secret",
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            "WTF_CSRF_ENABLED": False,
            "RATELIMIT_ENABLED": False,
            "TURNSTILE_ENABLED": False,
            "EMAIL_VERIFICATION_REQUIRED": True,
            "SMTP_HOST": "smtp.example.test",
            "SMTP_PORT": 587,
            "SMTP_USERNAME": "mailer@example.test",
            "SMTP_PASSWORD": "test-only-password",
            "SMTP_FROM_EMAIL": "mailer@example.test",
            "SMTP_STARTTLS": True,
        }
    )
    client = application.test_client()
    dispatcher = application.extensions["account_email_dispatcher"]

    healthy_response = client.get("/status")
    assert healthy_response.status_code == 200
    assert healthy_response.get_json()["account_email"] == {
        "configured": True,
        "health": "healthy",
        "required": True,
        "worker_alive": True,
    }

    application.config["SMTP_PASSWORD"] = ""
    missing_configuration = client.get("/status")
    assert missing_configuration.status_code == 503
    assert missing_configuration.get_json()["account_email"]["configured"] is False
    application.config["SMTP_PASSWORD"] = "test-only-password"
    assert client.get("/status").status_code == 200

    assert dispatcher.stop() is True
    failed_response = client.get("/status")
    failed_payload = failed_response.get_json()
    assert failed_response.status_code == 503
    assert failed_payload["ready"] is False
    assert failed_payload["account_email"]["health"] == "unhealthy"
    assert failed_payload["account_email"]["worker_alive"] is False
