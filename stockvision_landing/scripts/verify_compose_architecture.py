from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


EXPECTED_SERVICES = frozenset({"web", "prediction-worker", "database"})
DIGEST_IMAGE_PATTERN = re.compile(
    r"ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[0-9a-f]{64}"
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def compose_config(compose_file: Path) -> dict[str, object]:
    completed = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(compose_file),
            "config",
            "--format",
            "json",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return json.loads(completed.stdout)


def volume_for(service: dict[str, object], target: str) -> dict[str, object]:
    volumes = service.get("volumes") or []
    for volume in volumes:
        if volume.get("target") == target:
            return volume
    raise AssertionError(f"Missing volume mounted at {target}")


def verify(config: dict[str, object], *, production: bool = False) -> None:
    services = config.get("services") or {}
    require(
        frozenset(services) == EXPECTED_SERVICES,
        "Compose must define exactly web, prediction-worker, and database.",
    )
    web = services["web"]
    worker = services["prediction-worker"]
    database = services["database"]

    require(
        str(database.get("image", "")).startswith("postgres:"),
        "The database service must use the official PostgreSQL image.",
    )
    if production:
        require(not web.get("build"), "Production web must use a published image.")
        require(
            not worker.get("build"),
            "Production prediction worker must use a published image.",
        )
        require(
            DIGEST_IMAGE_PATTERN.fullmatch(str(web.get("image", ""))) is not None,
            "Production web must use a content-addressed GHCR image digest.",
        )
        require(
            DIGEST_IMAGE_PATTERN.fullmatch(str(worker.get("image", ""))) is not None,
            "Production prediction worker must use a content-addressed GHCR image digest.",
        )
        require(
            web.get("image") != worker.get("image"),
            "Production web and prediction images must be different.",
        )
    else:
        require(
            web.get("build", {}).get("dockerfile")
            == "stockvision_landing/web/Dockerfile.web",
            "The web service must build Dockerfile.web.",
        )
        require(
            worker.get("build", {}).get("dockerfile")
            == "stockvision_landing/web/Dockerfile.prediction",
            "The prediction service must build Dockerfile.prediction.",
        )

    for service_name, service in services.items():
        ports = service.get("ports") or []
        if service_name == "web":
            require(len(ports) == 1, "Web must publish exactly one port.")
            require(
                ports[0].get("target") == 5000
                and ports[0].get("host_ip") == "127.0.0.1",
                "Web must bind container port 5000 to loopback only.",
            )
        else:
            require(not ports, f"{service_name} must not publish a host port.")
        require(
            not service.get("privileged", False),
            f"{service_name} must not run privileged.",
        )

    networks = config.get("networks") or {}
    require(
        networks.get("backend", {}).get("internal") is True,
        "The backend database network must be internal.",
    )
    require(
        set(database.get("networks") or {}) == {"backend"},
        "PostgreSQL must attach only to the internal backend network.",
    )
    require(
        set(web.get("networks") or {}) == {"frontend", "backend"},
        "Web must bridge only the frontend and internal backend networks.",
    )
    require(
        set(worker.get("networks") or {}) == {"backend", "prediction-egress"},
        "Prediction worker needs internal DB access and outbound market-data access.",
    )

    web_environment = web.get("environment") or {}
    worker_environment = worker.get("environment") or {}
    require(
        web_environment.get("STOCKVISION_SERVICE_ROLE") == "web",
        "Missing web role.",
    )
    require(
        worker_environment.get("STOCKVISION_SERVICE_ROLE") == "prediction",
        "Missing prediction role.",
    )
    require(
        str(web_environment.get("LIVE_PREDICTIONS_ENABLED")) == "0",
        "The web process must never start the prediction loop.",
    )
    require(
        bool(web_environment.get("DATABASE_URL"))
        and web_environment.get("DATABASE_URL")
        == worker_environment.get("DATABASE_URL"),
        "Both application services must use the same DATABASE_URL.",
    )

    database_volume = volume_for(database, "/var/lib/postgresql/data")
    require(
        database_volume.get("source") == "postgres-data",
        "PostgreSQL must use the persistent postgres-data volume.",
    )
    web_state = volume_for(web, "/app/prediction-state")
    worker_state = volume_for(worker, "/app/prediction-state")
    require(
        web_state.get("source") == "prediction-state"
        and web_state.get("read_only") is True,
        "Web must mount prediction-state read-only.",
    )
    require(
        worker_state.get("source") == "prediction-state"
        and not worker_state.get("read_only", False),
        "Prediction worker must own the writable prediction-state mount.",
    )
    require(bool(database.get("healthcheck")), "PostgreSQL needs a healthcheck.")
    if production:
        require(
            str(web_environment.get("HTTPS_SECURITY_ENABLED")) == "1",
            "Production must enable HTTPS-aware cookie and header security.",
        )
        require(
            int(web_environment.get("TRUSTED_PROXY_HOPS", 0)) >= 1,
            "Production must declare its trusted reverse-proxy hop count.",
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify the security and ownership boundaries in Docker Compose."
    )
    parser.add_argument(
        "compose_file",
        nargs="?",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "docker-compose.yml",
    )
    parser.add_argument(
        "--production",
        action="store_true",
        help="Require published GHCR images and production security defaults.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    compose_file = args.compose_file.expanduser().resolve()
    try:
        verify(compose_config(compose_file), production=args.production)
    except (AssertionError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"Compose architecture verification failed: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print("docker compose config failed", file=sys.stderr)
        if exc.stderr:
            print(exc.stderr, file=sys.stderr)
        return exc.returncode or 1
    mode = "production" if args.production else "development"
    print(
        f"Compose architecture verified ({mode}): "
        "web, prediction worker, PostgreSQL."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
