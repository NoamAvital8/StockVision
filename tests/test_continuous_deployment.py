from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml"
HETZNER_ROOT = REPOSITORY_ROOT / "stockvision_landing" / "deploy" / "hetzner"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_production_compose_preserves_three_service_private_boundary():
    compose = read(HETZNER_ROOT / "docker-compose.hetzner.yml")

    assert compose.count("\n  database:\n") == 1
    assert compose.count("\n  web:\n") == 1
    assert compose.count("\n  prediction-worker:\n") == 1
    assert "\n  clamav:\n" not in compose
    assert "    build:" not in compose
    assert "image: postgres:17-alpine" in compose
    assert "${STOCKVISION_WEB_IMAGE_REF:?" in compose
    assert "${STOCKVISION_PREDICTION_IMAGE_REF:?" in compose
    assert "STOCKVISION_IMAGE_TAG" not in compose
    assert compose.count("    ports:") == 1
    assert '"127.0.0.1:${WEB_PORT:-5000}:5000"' in compose
    assert "internal: true" in compose
    assert 'HTTPS_SECURITY_ENABLED: ${HTTPS_SECURITY_ENABLED:-1}' in compose
    assert 'TRUSTED_PROXY_HOPS: ${TRUSTED_PROXY_HOPS:-1}' in compose
    assert 'MARKET_NEWS_ENABLED: ${MARKET_NEWS_ENABLED:-1}' in compose
    assert (
        'MARKET_NEWS_CACHE_TTL_SECONDS: '
        '${MARKET_NEWS_CACHE_TTL_SECONDS:-600}' in compose
    )
    assert compose.count("source: prediction-state") == 2
    assert compose.count("read_only: true") == 1


def test_ci_supplies_production_compose_digest_references():
    """Keep the CI parser aligned with production Compose's required inputs."""
    workflow = read(WORKFLOW)

    assert "STOCKVISION_WEB_IMAGE_REF:" in workflow
    assert "STOCKVISION_PREDICTION_IMAGE_REF:" in workflow
    assert "STOCKVISION_WEB_IMAGE:" not in workflow
    assert "STOCKVISION_PREDICTION_IMAGE:" not in workflow


def test_cd_is_main_only_gated_and_depends_on_complete_ci():
    workflow = read(WORKFLOW)

    deploy = workflow.split("\n  deploy-production:\n", 1)[1]
    assert "      - tests\n      - container-architecture" in deploy
    assert "github.ref == 'refs/heads/main'" in deploy
    assert "vars.HETZNER_VM_DEPLOY_ENABLED == 'true'" in deploy
    assert "name: production" in deploy
    assert "packages: write" in deploy
    assert deploy.count("uses: docker/build-push-action@v6") == 2
    assert "${{ github.sha }}" in deploy
    assert "steps.build-web.outputs.digest" in deploy
    assert "steps.build-prediction.outputs.digest" in deploy
    assert "@sha256:[0-9a-f]{64}" in deploy
    assert "ssh-keyscan" not in workflow
    assert "secrets.HETZNER_VM_SSH_PRIVATE_KEY" in deploy
    assert "secrets.HETZNER_VM_KNOWN_HOSTS" in deploy
    assert "StrictHostKeyChecking=yes" in deploy
    assert "GHCR_TOKEN: ${{ secrets.GITHUB_TOKEN }}" in deploy
    assert 'docker login ghcr.io --username \'$GHCR_USER\' --password-stdin' in deploy
    assert "docker logout ghcr.io" in deploy


def test_deployer_has_backup_health_lock_and_automatic_image_rollback():
    deployer = read(HETZNER_ROOT / "deploy.sh")

    assert "set -Eeuo pipefail" in deployer
    assert "flock -n" in deployer
    assert "pg_dump" in deployer
    assert "compose_for_images \"$WEB_IMAGE_REF\" \"$PREDICTION_IMAGE_REF\"" in deployer
    assert "@sha256:[0-9a-f]{64}" in deployer
    assert "--wait-timeout 300" in deployer
    assert '"http://${published}/status"' in deployer
    assert '"ready"[[:space:]]*:[[:space:]]*true' in deployer
    assert "verify_account_email_delivery()" in deployer
    assert "flask --app main:app check-account-email" in deployer
    assert deployer.index(
        'verify_account_email_delivery "$WEB_IMAGE_REF"'
    ) < deployer.index('record_release_state "$RELEASE_SHA"')
    assert "Rolling back application images" in deployer
    assert '"$previous_web_image_ref" "$previous_prediction_image_ref"' in deployer
    assert "down --volumes" not in deployer
    assert "deployed-release-state" in deployer


def test_hetzner_runbook_documents_secrets_tls_and_remaining_acceptance():
    runbook = read(HETZNER_ROOT / "README.md")

    for required_text in (
        "HETZNER_VM_DEPLOY_ENABLED",
        "HETZNER_VM_SSH_PRIVATE_KEY",
        "HETZNER_VM_KNOWN_HOSTS",
        "required reviewer",
        "127.0.0.1:5000",
        "pre-deploy",
        "Automatic image rollback does not restore a database dump",
        "off-host backup",
        "central logs",
    ):
        assert required_text in runbook

    assert "same VM" in runbook
    assert "does not claim" in runbook
