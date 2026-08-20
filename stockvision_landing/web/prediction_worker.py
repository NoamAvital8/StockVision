from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from website import create_app


LOGGER = logging.getLogger("stockvision.prediction_worker")
UTC = timezone.utc
ERROR_PHASES = frozenset({"error", "failed", "stopped"})


def environment_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def configured_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default)).expanduser().resolve()


def atomic_json_write(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=True, sort_keys=True),
        encoding="utf-8",
    )
    temporary.replace(path)


def active_symbols_from_database(database_url: str) -> list[str]:
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT symbol FROM managed_symbol "
                    "WHERE is_active IS TRUE ORDER BY symbol"
                )
            )
            return [str(row[0]).strip().upper() for row in rows if row[0]]
    finally:
        engine.dispose()


def wait_for_active_symbols(database_url: str) -> list[str]:
    timeout_seconds = max(
        1.0,
        float(os.environ.get("PREDICTION_DATABASE_WAIT_SECONDS", "180")),
    )
    deadline = monotonic() + timeout_seconds
    last_error: Exception | None = None
    while monotonic() < deadline:
        try:
            symbols = active_symbols_from_database(database_url)
            if symbols:
                return symbols
            last_error = RuntimeError("managed_symbol contains no active symbols")
        except (SQLAlchemyError, OSError) as exc:
            last_error = exc
        sleep(2)
    raise RuntimeError(
        "The prediction worker could not load active symbols from PostgreSQL "
        f"within {timeout_seconds:.0f} seconds."
    ) from last_error


def health_payload(
    *,
    enabled: bool,
    phase: str,
    worker_alive: bool,
    details: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "service": "prediction-worker",
        "enabled": enabled,
        "phase": phase,
        "worker_alive": worker_alive,
        "updated_at": datetime.now(tz=UTC).isoformat(),
        "details": details or {},
    }


def healthcheck(path: Path, max_age_seconds: float) -> int:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        updated_at = datetime.fromisoformat(str(payload["updated_at"]))
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        age_seconds = (datetime.now(tz=UTC) - updated_at).total_seconds()
        phase = str(payload.get("phase", "")).lower()
        healthy = (
            payload.get("service") == "prediction-worker"
            and bool(payload.get("worker_alive"))
            and phase not in ERROR_PHASES
            and age_seconds <= max_age_seconds
        )
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        healthy = False
    return 0 if healthy else 1


def run_worker() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    state_path = configured_path(
        "PREDICTION_STATE_PATH",
        "/app/prediction-state/live_predictions.json",
    )
    health_path = configured_path(
        "PREDICTION_WORKER_HEALTH_PATH",
        "/app/prediction-state/worker_health.json",
    )
    heartbeat_seconds = max(
        1.0,
        float(os.environ.get("PREDICTION_WORKER_HEARTBEAT_SECONDS", "5")),
    )
    stop_event = threading.Event()

    def request_stop(signum: int, frame: object) -> None:
        del frame
        LOGGER.info("Received signal %s; stopping prediction worker", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    enabled = environment_bool("PREDICTION_WORKER_ENABLED", True)
    if not enabled:
        LOGGER.info("Prediction execution is disabled; publishing idle health")
        while not stop_event.is_set():
            atomic_json_write(
                health_path,
                health_payload(
                    enabled=False,
                    phase="disabled",
                    worker_alive=True,
                ),
            )
            stop_event.wait(heartbeat_seconds)
        return 0

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        LOGGER.error("DATABASE_URL is required by the prediction worker")
        atomic_json_write(
            health_path,
            health_payload(
                enabled=True,
                phase="error",
                worker_alive=False,
                details={"reason": "DATABASE_URL is missing"},
            ),
        )
        return 2

    try:
        symbols = wait_for_active_symbols(database_url)
    except Exception as exc:
        LOGGER.exception("Prediction database initialization failed")
        atomic_json_write(
            health_path,
            health_payload(
                enabled=True,
                phase="error",
                worker_alive=False,
                details={"reason": f"{type(exc).__name__}: {exc}"},
            ),
        )
        return 2

    LOGGER.info("Loaded %d active symbols from PostgreSQL", len(symbols))
    os.environ["LIVE_PREDICTION_STATE_PATH"] = str(state_path)
    application = create_app(
        {
            # The worker controls the service lifecycle below so startup and
            # heartbeat failures have one authoritative exit path.
            "LIVE_PREDICTIONS_ENABLED": False,
            "EMAIL_VERIFICATION_REQUIRED": False,
        }
    )
    service = application.extensions["live_prediction_service"]
    service.start()
    try:
        while not stop_event.is_set():
            status = service.status_snapshot()
            worker_alive = bool(status.get("worker_alive"))
            phase = str(status.get("phase") or "unknown")
            atomic_json_write(
                health_path,
                health_payload(
                    enabled=True,
                    phase=phase,
                    worker_alive=worker_alive,
                    details={
                        "symbols_configured": status.get("symbols_configured", 0),
                        "symbols_predicted": status.get("symbols_predicted", 0),
                        "last_completed_at": status.get("last_completed_at"),
                        "next_run_at": status.get("next_run_at"),
                    },
                ),
            )
            if not worker_alive or phase.lower() in ERROR_PHASES:
                LOGGER.error("Prediction service stopped in phase %s", phase)
                return 1
            stop_event.wait(heartbeat_seconds)
    finally:
        service.stop()
        atomic_json_write(
            health_path,
            health_payload(
                enabled=True,
                phase="stopping",
                worker_alive=True,
            ),
        )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the StockVision prediction worker")
    parser.add_argument(
        "--healthcheck",
        action="store_true",
        help="Validate the worker heartbeat and exit without starting predictions.",
    )
    parser.add_argument(
        "--health-file",
        type=Path,
        default=None,
        help="Heartbeat path used with --healthcheck.",
    )
    parser.add_argument(
        "--max-age",
        type=float,
        default=45.0,
        help="Maximum heartbeat age in seconds.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.healthcheck:
        health_path = args.health_file or configured_path(
            "PREDICTION_WORKER_HEALTH_PATH",
            "/app/prediction-state/worker_health.json",
        )
        return healthcheck(health_path.resolve(), args.max_age)
    return run_worker()


if __name__ == "__main__":
    sys.exit(main())
