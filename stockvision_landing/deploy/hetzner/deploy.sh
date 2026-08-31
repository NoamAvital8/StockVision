#!/usr/bin/env bash
set -Eeuo pipefail

umask 077

readonly RELEASE_SHA="${1:?usage: deploy.sh RELEASE_SHA WEB_IMAGE_REF PREDICTION_IMAGE_REF}"
readonly WEB_IMAGE_REF="${2:?usage: deploy.sh RELEASE_SHA WEB_IMAGE_REF PREDICTION_IMAGE_REF}"
readonly PREDICTION_IMAGE_REF="${3:?usage: deploy.sh RELEASE_SHA WEB_IMAGE_REF PREDICTION_IMAGE_REF}"
readonly DEPLOY_ROOT="${STOCKVISION_DEPLOY_ROOT:-/opt/stockvision}"
readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.hetzner.yml"
readonly SHARED_DIR="${DEPLOY_ROOT}/shared"
readonly ENV_FILE="${SHARED_DIR}/.env"
readonly STATE_FILE="${SHARED_DIR}/deployed-release-state"
readonly BACKUP_DIR="${DEPLOY_ROOT}/backups"
readonly LOCK_FILE="${SHARED_DIR}/deploy.lock"

fail() {
  printf 'Deployment refused: %s\n' "$*" >&2
  exit 1
}

[[ "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "release must be a full Git SHA"
[[ "$WEB_IMAGE_REF" =~ ^ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$ ]] \
  || fail "web image must be a GHCR sha256 digest reference"
[[ "$PREDICTION_IMAGE_REF" =~ ^ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$ ]] \
  || fail "prediction image must be a GHCR sha256 digest reference"
[[ "$WEB_IMAGE_REF" != "$PREDICTION_IMAGE_REF" ]] \
  || fail "web and prediction images must be different"

for command_name in curl docker flock grep stat; do
  command -v "$command_name" >/dev/null 2>&1 || fail "missing command: ${command_name}"
done
docker compose version >/dev/null 2>&1 || fail "Docker Compose plugin is unavailable"
[[ -f "$COMPOSE_FILE" ]] || fail "missing production Compose file"
[[ -f "$ENV_FILE" ]] || fail "create ${ENV_FILE} before enabling deployment"

env_mode="$(stat -c '%a' "$ENV_FILE")"
[[ "${env_mode: -2}" == "00" ]] || fail "${ENV_FILE} must not be readable by group or others (chmod 600)"

mkdir -p "$BACKUP_DIR" "$SHARED_DIR"
exec 9>"$LOCK_FILE"
flock -n 9 || fail "another deployment is already running"

compose_for_images() (
  export STOCKVISION_WEB_IMAGE_REF="$1"
  export STOCKVISION_PREDICTION_IMAGE_REF="$2"
  shift 2
  exec docker compose \
    --project-name stockvision \
    --env-file "$ENV_FILE" \
    --file "$COMPOSE_FILE" \
    "$@"
)

verify_readiness() {
  local web_image_ref="$1"
  local prediction_image_ref="$2"
  local published status_body

  published="$(compose_for_images "$web_image_ref" "$prediction_image_ref" \
    port web 5000 | tail -n 1)"
  [[ "$published" =~ ^127\.0\.0\.1:[0-9]+$ ]] || {
    printf 'Unexpected web binding: %s\n' "$published" >&2
    return 1
  }
  status_body="$(curl \
    --fail \
    --silent \
    --show-error \
    --retry 5 \
    --retry-all-errors \
    --retry-delay 2 \
    --connect-timeout 5 \
    --max-time 15 \
    "http://${published}/status")"
  grep -Eq '"status"[[:space:]]*:[[:space:]]*"OK"' <<<"$status_body"
  grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' <<<"$status_body"
}

verify_account_email_delivery() {
  local web_image_ref="$1"
  local prediction_image_ref="$2"

  compose_for_images "$web_image_ref" "$prediction_image_ref" \
    exec -T web flask --app main:app check-account-email
}

previous_release_sha=""
previous_web_image_ref=""
previous_prediction_image_ref=""
if [[ -f "$STATE_FILE" ]]; then
  IFS=$'\t' read -r \
    previous_release_sha \
    previous_web_image_ref \
    previous_prediction_image_ref \
    state_extra < "$STATE_FILE"
  [[ -z "${state_extra:-}" ]] || fail "invalid previous deployment state"
  [[ "$previous_release_sha" =~ ^[0-9a-f]{40}$ ]] \
    || fail "invalid previous release SHA"
  [[ "$previous_web_image_ref" =~ ^ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$ ]] \
    || fail "invalid previous web image digest"
  [[ "$previous_prediction_image_ref" =~ ^ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}$ ]] \
    || fail "invalid previous prediction image digest"
fi

record_release_state() {
  local release_sha="$1"
  local web_image_ref="$2"
  local prediction_image_ref="$3"

  printf '%s\t%s\t%s\n' \
    "$release_sha" "$web_image_ref" "$prediction_image_ref" \
    > "${STATE_FILE}.tmp"
  mv -f "${STATE_FILE}.tmp" "$STATE_FILE"
}

deployment_started=0
rollback_succeeded=0

on_error() {
  local exit_code=$?
  trap - ERR
  printf 'Release %s failed. Recent service logs follow.\n' "$RELEASE_SHA" >&2
  compose_for_images "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF" \
    logs --no-color --tail 200 \
    database web prediction-worker >&2 || true

  if [[ "$deployment_started" == "1" && -n "$previous_release_sha" ]]; then
    printf 'Rolling back application images to release %s.\n' \
      "$previous_release_sha" >&2
    if compose_for_images \
        "$previous_web_image_ref" "$previous_prediction_image_ref" \
        pull web prediction-worker \
      && compose_for_images \
        "$previous_web_image_ref" "$previous_prediction_image_ref" \
        up \
        --detach \
        --no-build \
        --remove-orphans \
        --wait \
        --wait-timeout 300 \
      && verify_readiness \
        "$previous_web_image_ref" "$previous_prediction_image_ref"; then
      rollback_succeeded=1
      record_release_state \
        "$previous_release_sha" \
        "$previous_web_image_ref" \
        "$previous_prediction_image_ref"
      printf 'Rollback to release %s succeeded.\n' \
        "$previous_release_sha" >&2
    else
      printf 'Automatic rollback failed; operator action is required.\n' >&2
    fi
  elif [[ "$deployment_started" == "1" ]]; then
    printf 'No previously recorded release exists for automatic rollback.\n' >&2
  fi

  if [[ "$rollback_succeeded" == "1" ]]; then
    exit "$exit_code"
  fi
  exit "$exit_code"
}
trap on_error ERR

compose_for_images "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF" config --quiet

probe_web_image_ref="${previous_web_image_ref:-$WEB_IMAGE_REF}"
probe_prediction_image_ref="${previous_prediction_image_ref:-$PREDICTION_IMAGE_REF}"
if compose_for_images "$probe_web_image_ref" "$probe_prediction_image_ref" \
  ps --status running --services \
  | grep -Fxq database; then
  backup_timestamp="$(date -u +'%Y%m%dT%H%M%SZ')"
  backup_tmp="${BACKUP_DIR}/predeploy-${backup_timestamp}-${RELEASE_SHA}.dump.tmp"
  backup_file="${backup_tmp%.tmp}"
  printf 'Creating pre-deployment PostgreSQL backup %s.\n' "$backup_file"
  compose_for_images "$probe_web_image_ref" "$probe_prediction_image_ref" \
    exec -T database sh -ceu \
    'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' \
    > "$backup_tmp"
  [[ -s "$backup_tmp" ]] || fail "PostgreSQL backup is empty"
  mv -f "$backup_tmp" "$backup_file"
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'predeploy-*.dump' \
    -mtime +14 -delete
fi

printf 'Pulling content-addressed release %s.\n' "$RELEASE_SHA"
compose_for_images "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF" \
  pull database web prediction-worker

deployment_started=1
compose_for_images "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF" up \
  --detach \
  --no-build \
  --remove-orphans \
  --wait \
  --wait-timeout 300
verify_readiness "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF"
verify_account_email_delivery "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF"

record_release_state "$RELEASE_SHA" "$WEB_IMAGE_REF" "$PREDICTION_IMAGE_REF"
printf 'Release %s is healthy and active.\n' "$RELEASE_SHA"
