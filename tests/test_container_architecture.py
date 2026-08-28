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
    assert "av>=18.1,<19" in requirements
    assert "requirements-web.txt" in dockerfile


def test_web_entrypoint_repairs_upload_volume_then_drops_root_privileges():
    """Keep upload storage writable without running Gunicorn as root.

    :return: Nothing. Assertions verify ownership repair, privilege dropping,
        and Dockerfile wiring for the web entrypoint.
    """
    dockerfile = read("Dockerfile.web")
    entrypoint = read("web-entrypoint.sh")

    assert 'ENTRYPOINT ["/usr/local/bin/web-entrypoint"]' in dockerfile
    assert "sed -i 's/\\r$//' /usr/local/bin/web-entrypoint" in dockerfile
    assert 'chown stockvision:stockvision "$forum_upload_dir"' in entrypoint
    assert "--reuid=stockvision" in entrypoint
    assert "--regid=stockvision" in entrypoint
    assert 'exec "$@"' in entrypoint


def test_shell_entrypoints_are_checked_out_with_linux_line_endings():
    """Prevent Windows checkouts from breaking Linux container shebangs."""
    attributes = (REPOSITORY_ROOT / ".gitattributes").read_text(encoding="utf-8")

    assert "*.sh text eol=lf" in attributes.splitlines()


def test_prediction_image_owns_inference_runtime_and_models():
    dockerfile = read("Dockerfile.prediction")
    worker = read("prediction_worker.py")

    assert "torch==${TORCH_CPU_VERSION}" in dockerfile
    assert "model_artifacts /workspace/model_artifacts" in dockerfile
    assert "prediction_worker.py" in dockerfile
    assert "requirements-prediction.txt" in dockerfile
    assert "av>=18.1,<19" not in read("requirements-prediction.txt").lower()
    assert "from website import create_app" in worker
    assert 'application.extensions["live_prediction_service"]' in worker


def test_compose_declares_three_service_roles_and_one_published_port():
    """Verify only three images run and web security settings are wired."""
    compose = (
        REPOSITORY_ROOT / "stockvision_landing" / "docker-compose.yml"
    ).read_text(encoding="utf-8")

    assert "  database:" in compose
    assert "  web:" in compose
    assert "  prediction-worker:" in compose
    assert "  clamav:" not in compose
    assert "image: postgres:" in compose
    assert compose.count("    ports:") == 1
    assert 'LIVE_PREDICTIONS_ENABLED: "0"' in compose
    assert "TURNSTILE_ENABLED: ${TURNSTILE_ENABLED:-1}" in compose
    assert "TRUSTED_PROXY_HOPS: ${TRUSTED_PROXY_HOPS:-0}" in compose
    assert "TURNSTILE_TEST_MODE: ${TURNSTILE_TEST_MODE:-0}" in compose
    assert "TURNSTILE_SITE_KEY: ${TURNSTILE_SITE_KEY:-}" in compose
    assert "TURNSTILE_SECRET_KEY: ${TURNSTILE_SECRET_KEY:-}" in compose
    assert "DB_CONNECT_TIMEOUT_SECONDS: ${DB_CONNECT_TIMEOUT_SECONDS:-2}" in compose
    assert "HOME_MARKET_DATA_ENABLED: ${HOME_MARKET_DATA_ENABLED:-1}" in compose
    assert "MARKET_NEWS_ENABLED: ${MARKET_NEWS_ENABLED:-1}" in compose
    assert (
        "MARKET_NEWS_CACHE_TTL_SECONDS: "
        "${MARKET_NEWS_CACHE_TTL_SECONDS:-600}" in compose
    )
    assert "FORUM_VIDEO_MAX_BYTES: ${FORUM_VIDEO_MAX_BYTES:-1048576}" in compose
    assert "CHAT_IMAGE_MAX_BYTES: ${CHAT_IMAGE_MAX_BYTES:-1048576}" in compose
    assert "CHAT_VIDEO_MAX_BYTES: ${CHAT_VIDEO_MAX_BYTES:-1048576}" in compose
    assert "CHAT_DEMO_SEED_ENABLED: ${CHAT_DEMO_SEED_ENABLED:-1}" in compose
    assert (
        "CHAT_DEMO_PASSWORD: "
        "${CHAT_DEMO_PASSWORD:-StockVisionChatDemo2026!}" in compose
    )
    assert (
        "FORUM_VIDEO_PROBE_TIMEOUT_SECONDS: "
        "${FORUM_VIDEO_PROBE_TIMEOUT_SECONDS:-5}" in compose
    )
    assert "CLAMAV_HOST: ${CLAMAV_HOST:-}" in compose
    assert (
        "FORUM_VIDEO_VIRUS_SCAN_REQUIRED: "
        "${FORUM_VIDEO_VIRUS_SCAN_REQUIRED:-0}" in compose
    )
    assert "STOCKVISION_SERVICE_ROLE: prediction" in compose
    assert "YFINANCE_CACHE_DIR: /app/yfinance-cache" in compose
    assert "internal: true" in compose


def test_checked_in_turnstile_environment_fails_closed():
    """Keep always-pass provider keys out of ordinary checkout defaults."""
    example_lines = (
        REPOSITORY_ROOT / "stockvision_landing" / ".env.example"
    ).read_text(encoding="utf-8").splitlines()
    settings = {
        name: value
        for line in example_lines
        if line and not line.lstrip().startswith("#") and "=" in line
        for name, value in (line.split("=", 1),)
    }

    assert settings["TURNSTILE_ENABLED"] == "1"
    assert settings["TURNSTILE_TEST_MODE"] == "0"
    assert settings["TURNSTILE_SITE_KEY"] == ""
    assert settings["TURNSTILE_SECRET_KEY"] == ""


def test_prediction_state_has_single_writer():
    compose = (
        REPOSITORY_ROOT / "stockvision_landing" / "docker-compose.yml"
    ).read_text(encoding="utf-8")

    assert compose.count("source: prediction-state") == 2
    assert compose.count("read_only: true") == 1
