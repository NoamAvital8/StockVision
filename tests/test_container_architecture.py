from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = REPOSITORY_ROOT / "stockvision_landing" / "web"


def read(name: str) -> str:
    return (WEB_ROOT / name).read_text(encoding="utf-8")


def test_web_image_excludes_inference_runtime_and_artifacts():
    dockerfile = read("Dockerfile.web")
    requirements = read("requirements-web.txt").lower()

    assert "model_artifacts" not in dockerfile
    assert "torch" not in requirements
    assert "xgboost" not in requirements
    assert "requirements-web.txt" in dockerfile


def test_web_entrypoint_repairs_upload_volume_then_drops_root_privileges():
    """Keep upload storage writable without running Gunicorn as root.

    :return: Nothing. Assertions verify ownership repair, privilege dropping,
        and Dockerfile wiring for the web entrypoint.
    """
    dockerfile = read("Dockerfile.web")
    entrypoint = read("web-entrypoint.sh")

    assert 'ENTRYPOINT ["/usr/local/bin/web-entrypoint"]' in dockerfile
    assert 'chown stockvision:stockvision "$forum_upload_dir"' in entrypoint
    assert "--reuid=stockvision" in entrypoint
    assert "--regid=stockvision" in entrypoint
    assert 'exec "$@"' in entrypoint


def test_prediction_image_owns_inference_runtime_and_models():
    dockerfile = read("Dockerfile.prediction")
    worker = read("prediction_worker.py")

    assert "torch==${TORCH_CPU_VERSION}" in dockerfile
    assert "model_artifacts /workspace/model_artifacts" in dockerfile
    assert "prediction_worker.py" in dockerfile
    assert "requirements-prediction.txt" in dockerfile
    assert "from website import create_app" in worker
    assert 'application.extensions["live_prediction_service"]' in worker


def test_compose_declares_three_service_roles_and_one_published_port():
    """Verify Compose exposes only web and wires CAPTCHA and live-data flags."""
    compose = (
        REPOSITORY_ROOT / "stockvision_landing" / "docker-compose.yml"
    ).read_text(encoding="utf-8")

    assert "  database:" in compose
    assert "  web:" in compose
    assert "  prediction-worker:" in compose
    assert "image: postgres:" in compose
    assert compose.count("    ports:") == 1
    assert 'LIVE_PREDICTIONS_ENABLED: "0"' in compose
    assert "TURNSTILE_ENABLED: ${TURNSTILE_ENABLED:-1}" in compose
    assert "TURNSTILE_TEST_MODE: ${TURNSTILE_TEST_MODE:-0}" in compose
    assert "TURNSTILE_SITE_KEY: ${TURNSTILE_SITE_KEY:-}" in compose
    assert "TURNSTILE_SECRET_KEY: ${TURNSTILE_SECRET_KEY:-}" in compose
    assert "HOME_MARKET_DATA_ENABLED: ${HOME_MARKET_DATA_ENABLED:-1}" in compose
    assert "STOCKVISION_SERVICE_ROLE: prediction" in compose
    assert "internal: true" in compose


def test_prediction_state_has_single_writer():
    compose = (
        REPOSITORY_ROOT / "stockvision_landing" / "docker-compose.yml"
    ).read_text(encoding="utf-8")

    assert compose.count("source: prediction-state") == 2
    assert compose.count("read_only: true") == 1
