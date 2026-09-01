from __future__ import annotations

import atexit
import copy
import json
import logging
import math
import os
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from numbers import Real
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd


NEW_YORK = ZoneInfo("America/New_York")
UTC = timezone.utc
BASE_MODEL_NAMES = ("mlp", "cnn", "xgboost", "gru", "linear")
LIVE_PREDICTION_INTERVAL_MINUTES = 5
LIVE_PREDICTION_SECOND = 0


@dataclass(frozen=True)
class LivePairSpec:
    name: str
    tp_pct: float
    sl_pct: float
    precision_at_cutoff: float


@dataclass(frozen=True)
class LivePredictionHealth:
    """Describe the readiness result for the live-prediction component."""

    overall_status: str
    ready: bool
    component_health: str
    http_status: int


def classify_live_prediction_health(
    enabled: bool,
    status: Mapping[str, object],
) -> LivePredictionHealth:
    """Classify live-prediction readiness from configuration and runtime state.

    Args:
        enabled: Whether live prediction refreshes are required by the app.
        status: One immutable-style snapshot of the prediction service state.

    Returns:
        A typed readiness result containing the overall label, readiness flag,
        component-health label, and HTTP status code.
    """
    if not enabled:
        return LivePredictionHealth(
            overall_status="OK",
            ready=True,
            component_health="disabled",
            http_status=200,
        )

    phase = str(status.get("phase") or "not_started")
    initialized = bool(status.get("initialized"))
    worker_alive = bool(status.get("worker_alive"))

    if phase in {"not_started", "starting", "loading_models", "warming"}:
        if worker_alive:
            return LivePredictionHealth(
                overall_status="STARTING",
                ready=False,
                component_health="starting",
                http_status=503,
            )

    if phase in {"ready", "running"} and initialized and worker_alive:
        return LivePredictionHealth(
            overall_status="OK",
            ready=True,
            component_health="healthy",
            http_status=200,
        )

    return LivePredictionHealth(
        overall_status="ERROR",
        ready=False,
        component_health="unhealthy",
        http_status=503,
    )


LIVE_PAIR_SPECS = (
    # Measured on the saved test predictions at each deployed live cutoff.
    LivePairSpec(
        "tp_0p75_sl_0p35",
        0.75,
        0.35,
        0.4365079365079365,
    ),
    LivePairSpec(
        "tp_1_sl_0p5",
        1.0,
        0.5,
        0.5,
    ),
)
PAIR_SPEC_BY_NAME = {spec.name: spec for spec in LIVE_PAIR_SPECS}
XNYS_CALENDAR = xcals.get_calendar(
    "XNYS",
    start="2020-01-01",
    end="2040-12-31",
)


def _environment_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def calibrated_display_score(
    meta_score: float | None,
    cutoff: float | None,
    precision_at_cutoff: float | None,
) -> float | None:
    """Return the legacy historical-precision estimate for one strategy.

    This metric is useful only inside a single strategy because each strategy
    has a different measured precision at its cutoff. It must not be used to
    rank BUY and WAIT results across strategies; use
    :func:`signal_display_score` for that user-facing comparison.

    :param meta_score: Meta-model output for the symbol and strategy.
    :param cutoff: Strategy-specific deployed BUY threshold.
    :param precision_at_cutoff: Measured test precision at that threshold.
    :return: Clamped historical-precision estimate, or ``None`` for invalid
        or missing numeric input.
    """
    values = (meta_score, cutoff, precision_at_cutoff)
    if any(
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(float(value))
        for value in values
    ):
        return None
    if float(cutoff) <= 0:
        return None
    scaled = float(meta_score) * float(precision_at_cutoff) / float(cutoff)
    return max(0.0, min(1.0, scaled))


def signal_display_score(
    meta_score: object,
    cutoff: object,
) -> float | None:
    """Normalize one strategy result around the shared 50% BUY boundary.

    Raw meta-model scores cannot be compared across strategies because their
    deployed cutoffs differ. This piecewise linear mapping puts the cutoff at
    exactly ``0.5`` for every strategy, maps valid WAIT values below ``0.5``,
    and maps valid BUY values to ``0.5`` or above. The result is a relative
    signal-strength score, not a probability of profit.

    :param meta_score: Numeric meta-model output in the inclusive 0-1 range.
    :param cutoff: Numeric BUY threshold in the inclusive 0-1 range and above
        zero.
    :return: Comparable signal strength in the inclusive 0-1 range, or
        ``None`` for Boolean, non-numeric, non-finite, or out-of-range input.
    """
    if any(
        isinstance(value, bool)
        or not isinstance(value, Real)
        or not math.isfinite(float(value))
        for value in (meta_score, cutoff)
    ):
        return None
    score = float(meta_score)
    threshold = float(cutoff)
    if not 0 <= score <= 1 or not 0 < threshold <= 1:
        return None
    if score < threshold:
        return 0.5 * score / threshold
    if threshold == 1:
        return 0.5
    return 0.5 + 0.5 * (score - threshold) / (1 - threshold)


def prediction_is_buy(meta_score: object, cutoff: object) -> bool:
    """Return whether valid model output reaches its strategy BUY cutoff.

    :param meta_score: Candidate meta-model output.
    :param cutoff: Candidate deployed strategy threshold.
    :return: ``True`` only for valid values whose normalized signal score is
        at least the common 50% BUY boundary.
    """
    score = signal_display_score(meta_score, cutoff)
    return bool(score is not None and score >= 0.5)


def resolve_project_root() -> Path:
    configured = os.environ.get("STOCKVISION_PROJECT_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[4]


def next_scheduled_run(
    after: datetime,
    interval_minutes: int = 5,
    second: int = 0,
) -> datetime:
    """Return the next completed-candle boundary in an actual NYSE session."""
    if interval_minutes <= 0 or 60 % interval_minutes != 0:
        raise ValueError("interval_minutes must be a positive divisor of 60")
    if not 0 <= second <= 59:
        raise ValueError("second must be between 0 and 59")

    after_utc = pd.Timestamp(after).tz_convert("UTC")
    start_day = after_utc.date()
    end_day = start_day + timedelta(days=15)
    sessions = XNYS_CALENDAR.sessions_in_range(start_day, end_day)
    candle_width = pd.Timedelta(minutes=interval_minutes)
    delay = pd.Timedelta(seconds=second)

    for session in sessions:
        market_open = XNYS_CALENDAR.session_open(session)
        market_close = XNYS_CALENDAR.session_close(session)
        boundary = market_open + candle_width
        while boundary <= market_close:
            candidate = boundary + delay
            if candidate > after_utc:
                return candidate.to_pydatetime().astimezone(NEW_YORK)
            boundary += candle_width

    raise RuntimeError("could not find a future live prediction time")


class LivePredictionService:
    def __init__(
        self,
        project_root: str | Path | None = None,
        state_path: str | Path | None = None,
        logger: logging.Logger | None = None,
        symbols: list[str] | tuple[str, ...] | None = None,
        publication_callback: Callable[
            [dict[str, dict[str, object]], datetime],
            None,
        ]
        | None = None,
        symbol_source: Callable[[], list[str] | tuple[str, ...]] | None = None,
    ) -> None:
        self.project_root = Path(project_root or resolve_project_root()).resolve()
        default_state_path = (
            Path(__file__).resolve().parents[2]
            / "instance"
            / "live_predictions.json"
        )
        self.state_path = Path(state_path or default_state_path).resolve()
        self.logger = logger or logging.getLogger(__name__)
        self.publication_callback = publication_callback
        self.symbol_source = symbol_source

        self.interval_minutes = LIVE_PREDICTION_INTERVAL_MINUTES
        self.schedule_second = LIVE_PREDICTION_SECOND
        self.run_on_start = _environment_bool(
            "LIVE_PREDICTION_RUN_ON_START",
            True,
        )
        self.torch_threads = int(os.environ.get("LIVE_PREDICTION_TORCH_THREADS", "6"))
        self.yahoo_threads = int(os.environ.get("LIVE_PREDICTION_YAHOO_THREADS", "8"))
        self.yahoo_chunk_size = int(
            os.environ.get("LIVE_PREDICTION_YAHOO_CHUNK_SIZE", "50")
        )

        self._lock = threading.RLock()
        self._cycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._models = None
        self._provider = None
        self._shared_state = None
        self._states: dict[str, object] = {}
        self._warm_fallback: dict[str, pd.Series] = {}
        self._requested_downloads: list[str] = []
        self._shared_symbols: list[str] = []
        self._symbols = (
            sorted({str(symbol).strip().upper() for symbol in symbols if symbol})
            if symbols is not None
            else self._read_configured_symbols()
        )
        self._predictions: dict[str, dict[str, object]] = {}
        self._status: dict[str, object] = {
            "phase": "not_started",
            "message": "Live prediction service has not started.",
            "running": False,
            "initialized": False,
            "symbols_configured": len(self._symbols),
            "symbols_with_state": 0,
            "symbols_predicted": 0,
            "last_started_at": None,
            "last_completed_at": None,
            "last_duration_seconds": None,
            "last_candle_time": None,
            "next_run_at": None,
            "schedule_timezone": str(NEW_YORK),
            "schedule_interval_minutes": self.interval_minutes,
            "schedule_second": self.schedule_second,
            "last_errors": {},
            "last_missing": [],
            "nonfinite_fills": 0,
            "nonfinite_details": {},
        }
        self._state_mtime_ns: int | None = None
        self._load_persisted_predictions()

    def _read_configured_symbols(self) -> list[str]:
        configured = os.environ.get("LIVE_PREDICTION_SYMBOLS", "").strip()
        if configured:
            return sorted(
                {
                    symbol.strip().upper()
                    for symbol in configured.replace(",", " ").split()
                    if symbol.strip()
                }
            )

        symbols: set[str] = set()
        for name in ("stocks.txt", "20_more_symbols.txt"):
            path = self.project_root / name
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                symbol = line.strip().upper()
                if symbol and not symbol.startswith("#"):
                    symbols.add(symbol)
        return sorted(symbols)

    @property
    def symbols(self) -> list[str]:
        return list(self._symbols)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._thread_main,
                name="stockvision-live-predictions",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def status_snapshot(self) -> dict[str, object]:
        """Return a detached status snapshot including current worker liveness.

        Args:
            None.

        Returns:
            A deep copy of the service status with ``worker_alive`` calculated
            from the current background thread.
        """
        self._refresh_external_snapshot()
        with self._lock:
            status = copy.deepcopy(self._status)
            status["worker_alive"] = bool(
                self._thread is not None and self._thread.is_alive()
            )
            return status

    def symbol_snapshot(self, symbol: str) -> dict[str, object] | None:
        normalized = str(symbol or "").strip().upper()
        self._refresh_external_snapshot()
        with self._lock:
            prediction = self._predictions.get(normalized)
            return self._prediction_with_display_scores(prediction)

    def all_predictions_snapshot(self) -> dict[str, object]:
        self._refresh_external_snapshot()
        with self._lock:
            return {
                "status": copy.deepcopy(self._status),
                "predictions": {
                    symbol: self._prediction_with_display_scores(prediction)
                    for symbol, prediction in self._predictions.items()
                },
            }

    def prediction_summary_snapshot(self) -> dict[str, object]:
        """Return comparable stock-level scores and derived BUY symbols.

        :return: Detached status, raw maximum meta scores, threshold-relative
            display scores, and symbols with at least one strategy at or above
            its own cutoff.
        """
        self._refresh_external_snapshot()
        with self._lock:
            meta_scores: dict[str, float] = {}
            display_scores: dict[str, float] = {}
            buy_symbols = []
            for symbol, prediction in self._predictions.items():
                if not isinstance(prediction, Mapping):
                    continue
                raw_pairs = prediction.get("pairs", {})
                pairs = raw_pairs if isinstance(raw_pairs, Mapping) else {}
                valid_pairs = [
                    pair for pair in pairs.values() if isinstance(pair, Mapping)
                ]
                if any(
                    prediction_is_buy(
                        pair.get("meta_score"),
                        pair.get("cutoff"),
                    )
                    for pair in valid_pairs
                ):
                    buy_symbols.append(symbol)
                scores = [
                    float(pair["meta_score"])
                    for pair in valid_pairs
                    if signal_display_score(
                        pair.get("meta_score"),
                        pair.get("cutoff"),
                    )
                    is not None
                ]
                if scores:
                    meta_scores[symbol] = max(scores)
                normalized_scores = []
                for pair in valid_pairs:
                    display_score = signal_display_score(
                        pair.get("meta_score"),
                        pair.get("cutoff"),
                    )
                    if display_score is not None:
                        normalized_scores.append(
                            (
                                display_score,
                                prediction_is_buy(
                                    pair.get("meta_score"),
                                    pair.get("cutoff"),
                                ),
                            )
                        )
                if normalized_scores:
                    buy_scores = [
                        score
                        for score, is_buy in normalized_scores
                        if is_buy
                    ]
                    display_scores[symbol] = max(
                        buy_scores
                        or [score for score, _ in normalized_scores]
                    )
            return {
                "status": copy.deepcopy(self._status),
                "buy_symbols": sorted(buy_symbols),
                "meta_scores": meta_scores,
                "display_scores": display_scores,
            }

    @staticmethod
    def _prediction_with_display_scores(prediction):
        """Return a detached prediction with safe, derived presentation data.

        :param prediction: Stored symbol prediction or ``None``.
        :return: Deep-copied prediction whose BUY flags and comparable display
            scores are derived from each pair's raw score and cutoff.
        """
        if not isinstance(prediction, Mapping):
            return None
        payload = copy.deepcopy(dict(prediction))
        raw_pairs = payload.get("pairs", {})
        if not isinstance(raw_pairs, dict):
            payload["pairs"] = {}
            return payload
        for pair_name, pair in raw_pairs.items():
            if not isinstance(pair, dict):
                continue
            spec = PAIR_SPEC_BY_NAME.get(pair_name)
            if spec is not None:
                pair["precision_at_cutoff"] = spec.precision_at_cutoff
                pair["precision_score"] = calibrated_display_score(
                    pair.get("meta_score"),
                    pair.get("cutoff"),
                    spec.precision_at_cutoff,
                )
            pair["display_score"] = signal_display_score(
                pair.get("meta_score"),
                pair.get("cutoff"),
            )
            pair["buy"] = prediction_is_buy(
                pair.get("meta_score"),
                pair.get("cutoff"),
            )
        return payload

    def _set_status(self, **values: object) -> None:
        with self._lock:
            self._status.update(values)

    def _thread_main(self) -> None:
        try:
            self._initialize()
            if self.run_on_start and not self._stop_event.is_set():
                self.run_prediction_cycle(use_startup_fallback=True)

            while not self._stop_event.is_set():
                target = next_scheduled_run(
                    datetime.now(tz=NEW_YORK),
                    interval_minutes=self.interval_minutes,
                    second=self.schedule_second,
                )
                self._set_status(
                    phase="ready",
                    message="Waiting for the next completed-candle scan.",
                    running=False,
                    next_run_at=target.isoformat(),
                )
                wait_seconds = max(
                    0.0,
                    (target - datetime.now(tz=NEW_YORK)).total_seconds(),
                )
                if self._stop_event.wait(wait_seconds):
                    break
                self.run_scheduled_prediction_cycle()
        except Exception as exc:
            self.logger.exception("Live prediction service stopped during startup")
            self._set_status(
                phase="error",
                message=f"{type(exc).__name__}: {exc}",
                running=False,
                initialized=False,
                next_run_at=None,
            )

    def _refresh_active_symbols(self) -> bool:
        """Synchronize worker symbols with the current managed-stock catalog.

        The web application changes active symbols without restarting the
        prediction container. This refresh runs only at scheduled boundaries;
        a changed set is persisted immediately so removed symbols cannot leave
        stale scores in the web snapshot.

        Returns:
            ``True`` when the configured symbol set changed, otherwise
            ``False``. Database failures retain the last known-good set.
        """
        if self.symbol_source is None:
            return False
        try:
            discovered = self.symbol_source()
            if isinstance(discovered, (str, bytes)):
                raise TypeError("symbol source must return a collection")
            refreshed = sorted(
                {
                    str(symbol).strip().upper()
                    for symbol in discovered
                    if str(symbol).strip()
                }
            )
        except Exception as exc:
            self.logger.warning(
                "Could not refresh active prediction symbols: %s",
                type(exc).__name__,
            )
            return False

        with self._lock:
            if refreshed == self._symbols:
                return False
            previous_count = len(self._symbols)
            active = set(refreshed)
            self._symbols = refreshed
            self._predictions = {
                symbol: prediction
                for symbol, prediction in self._predictions.items()
                if symbol in active
            }
            self._status.update(
                {
                    "symbols_configured": len(refreshed),
                    "symbols_predicted": len(self._predictions),
                }
            )

        self._persist()
        self.logger.info(
            "Active prediction symbols changed from %d to %d; rebuilding warm state.",
            previous_count,
            len(refreshed),
        )
        return True

    def run_scheduled_prediction_cycle(self) -> bool:
        """Refresh the catalog and run one scheduled inference cycle.

        A catalog change rebuilds warm feature state before inference and uses
        the newest warmup candle as a startup fallback. Unchanged cycles avoid
        that extra work.

        Returns:
            Whether the prediction cycle produced at least one result.
        """
        symbols_changed = self._refresh_active_symbols()
        if symbols_changed:
            self._initialize()
        return self.run_prediction_cycle(
            use_startup_fallback=symbols_changed,
        )

    def _import_pipeline(self):
        root_text = str(self.project_root)
        if root_text not in sys.path:
            sys.path.insert(0, root_text)

        from live_intraday_pipeline import (
            SHARED_TICKERS,
            ModelBundle,
            SharedMarketState,
            SymbolFeatureState,
            YahooFiveMinuteProvider,
            load_sector_map,
        )

        return {
            "SHARED_TICKERS": SHARED_TICKERS,
            "ModelBundle": ModelBundle,
            "SharedMarketState": SharedMarketState,
            "SymbolFeatureState": SymbolFeatureState,
            "YahooFiveMinuteProvider": YahooFiveMinuteProvider,
            "load_sector_map": load_sector_map,
        }

    @staticmethod
    def _completed_frames(
        frames: dict[str, pd.DataFrame],
        as_of_utc: datetime,
    ) -> dict[str, pd.DataFrame]:
        completed: dict[str, pd.DataFrame] = {}
        cutoff = pd.Timestamp(as_of_utc).tz_convert(None)
        candle_width = pd.Timedelta(minutes=5)
        for symbol, frame in frames.items():
            usable = frame[(frame.index + candle_width) <= cutoff].copy()
            if not usable.empty:
                completed[symbol] = usable
        return completed

    def _initialize(self) -> None:
        started = time.perf_counter()
        self._set_status(
            phase="loading_models",
            message="Loading the ten base models and two meta-models.",
            running=True,
            last_errors={},
        )
        pipeline = self._import_pipeline()

        self._models = pipeline["ModelBundle"](
            artifacts_root=self.project_root / "model_artifacts",
            torch_threads=self.torch_threads,
        )
        self._provider = pipeline["YahooFiveMinuteProvider"](
            interval="5m",
            chunk_size=self.yahoo_chunk_size,
            threads=self.yahoo_threads,
            show_progress=False,
        )
        sector_map = pipeline["load_sector_map"](
            self.project_root / "symbol_sectors.csv"
        )
        shared_tickers = pipeline["SHARED_TICKERS"]
        self._shared_symbols = sorted(set(shared_tickers.values()))
        self._requested_downloads = sorted(
            set([*self._symbols, *self._shared_symbols])
        )

        self._set_status(
            phase="warming",
            message="Downloading 60 days of five-minute warmup history.",
        )
        warmup = self._provider.download(
            self._requested_downloads,
            period="60d",
            desc="Website warmup",
        )
        completed = self._completed_frames(warmup.frames, datetime.now(tz=UTC))
        warm_history, self._warm_fallback = self._provider.split_newest(completed)

        self._states = {}
        state_errors: dict[str, str] = {}
        for symbol in self._symbols:
            history = warm_history.get(symbol)
            if history is None or history.empty:
                state_errors[symbol] = warmup.errors.get(
                    symbol,
                    "No completed warmup history.",
                )
                continue
            try:
                self._states[symbol] = pipeline["SymbolFeatureState"](
                    symbol=symbol,
                    sector=sector_map.get(symbol, "Unknown"),
                    history=history,
                    feature_columns=self._models.feature_columns,
                )
            except Exception as exc:
                state_errors[symbol] = f"{type(exc).__name__}: {exc}"

        shared_history = {
            symbol: warm_history[symbol]
            for symbol in self._shared_symbols
            if symbol in warm_history
        }
        self._shared_state = pipeline["SharedMarketState"](
            shared_history,
            shared_tickers=shared_tickers,
        )
        initialization_seconds = time.perf_counter() - started
        self._set_status(
            phase="ready",
            message="Warmup complete.",
            running=False,
            initialized=True,
            symbols_with_state=len(self._states),
            initialization_seconds=initialization_seconds,
            last_errors=state_errors,
            last_missing=warmup.missing,
        )
        self.logger.info(
            "Live predictions initialized for %d/%d symbols in %.2fs",
            len(self._states),
            len(self._symbols),
            initialization_seconds,
        )

    @staticmethod
    def _one_row_frame(row: pd.Series) -> pd.DataFrame:
        return pd.DataFrame([row.to_dict()], index=[pd.Timestamp(row.name)])

    def _latest_candidate(
        self,
        state,
        downloaded: pd.DataFrame | None,
        fallback: pd.Series | None,
    ) -> tuple[pd.Series | None, pd.DataFrame]:
        frame = downloaded
        if (frame is None or frame.empty) and fallback is not None:
            frame = self._one_row_frame(fallback)
        if frame is None or frame.empty:
            return None, pd.DataFrame()

        newer = frame[frame.index > state.history.index[-1]].sort_index()
        if newer.empty:
            return None, pd.DataFrame()
        catchup = newer.iloc[:-1].copy()
        candidate = newer.iloc[-1].copy()
        candidate.name = newer.index[-1]
        return candidate, catchup

    def run_prediction_cycle(self, use_startup_fallback: bool = False) -> bool:
        if not self._cycle_lock.acquire(blocking=False):
            return False
        try:
            return self._run_prediction_cycle(use_startup_fallback)
        finally:
            self._cycle_lock.release()

    def _run_prediction_cycle(self, use_startup_fallback: bool) -> bool:
        if (
            self._provider is None
            or self._models is None
            or self._shared_state is None
        ):
            raise RuntimeError("live prediction service is not initialized")

        cycle_started = time.perf_counter()
        started_at = datetime.now(tz=UTC)
        self._set_status(
            phase="running",
            message="Fetching completed candles and running model inference.",
            running=True,
            last_started_at=started_at.isoformat(),
            next_run_at=None,
        )

        latest = self._provider.download(
            self._requested_downloads,
            period="1d",
            desc="Website latest",
        )
        completed = self._completed_frames(latest.frames, datetime.now(tz=UTC))
        latest_shared = {
            ticker: completed[ticker]
            for ticker in self._shared_symbols
            if ticker in completed
        }
        self._shared_state.add_latest(latest_shared)

        feature_rows: list[dict[str, float]] = []
        successful_symbols: list[str] = []
        candle_times: dict[str, str] = {}
        close_prices: dict[str, float] = {}
        finalized_candles: dict[str, pd.Series] = {}
        cycle_errors: dict[str, str] = {}
        nonfinite_fills = 0
        nonfinite_details: dict[str, list[str]] = {}

        for symbol in sorted(self._states):
            state = self._states[symbol]
            fallback = self._warm_fallback.get(symbol) if use_startup_fallback else None
            candle, catchup = self._latest_candidate(
                state,
                completed.get(symbol),
                fallback,
            )
            if candle is None:
                cycle_errors[symbol] = "No newly completed five-minute candle."
                continue
            try:
                if not catchup.empty:
                    state.catch_up(catchup)
                shared_changes = self._shared_state.snapshot(pd.Timestamp(candle.name))
                row, fills = state.finalize(candle, shared_changes)
            except Exception as exc:
                cycle_errors[symbol] = f"{type(exc).__name__}: {exc}"
                continue

            feature_rows.append(row)
            successful_symbols.append(symbol)
            candle_times[symbol] = pd.Timestamp(candle.name).isoformat()
            close_prices[symbol] = float(candle["Close"])
            finalized_candles[symbol] = candle
            nonfinite_fills += fills
            if fills:
                nonfinite_details[symbol] = list(state.last_nonfinite_columns)

        if not feature_rows:
            duration = time.perf_counter() - cycle_started
            self._set_status(
                phase="ready",
                message="No new completed candle was available; previous predictions kept.",
                running=False,
                last_duration_seconds=duration,
                symbols_predicted=0,
                last_errors=cycle_errors,
                last_missing=latest.missing,
                nonfinite_fills=0,
                nonfinite_details={},
            )
            return False

        feature_frame = pd.DataFrame(feature_rows, index=successful_symbols)
        feature_frame = feature_frame.reindex(columns=self._models.feature_columns)
        pair_results = self._models.predict(
            symbols=successful_symbols,
            feature_frame=feature_frame,
            batch_size=4096,
        )

        generated_at = datetime.now(tz=UTC).isoformat()
        prediction_updates = {
            symbol: {
                "symbol": symbol,
                "candle_time": candle_times[symbol],
                "close": close_prices[symbol],
                "generated_at": generated_at,
                "pairs": {},
            }
            for symbol in successful_symbols
        }

        for result in pair_results:
            spec = PAIR_SPEC_BY_NAME[result.definition.name]
            for record in result.frame.to_dict(orient="records"):
                symbol = str(record["symbol"])
                score = float(record["meta_score"])
                pair_payload = {
                    "name": spec.name,
                    "tp_pct": spec.tp_pct,
                    "sl_pct": spec.sl_pct,
                    "meta_score": score,
                    "cutoff": float(record["cutoff"]),
                    "precision_at_cutoff": spec.precision_at_cutoff,
                    "precision_score": calibrated_display_score(
                        score,
                        float(record["cutoff"]),
                        spec.precision_at_cutoff,
                    ),
                    "display_score": signal_display_score(
                        score,
                        float(record["cutoff"]),
                    ),
                    "buy": prediction_is_buy(
                        score,
                        float(record["cutoff"]),
                    ),
                    "entry_close": close_prices[symbol],
                    "tp_price": close_prices[symbol] * (1 + spec.tp_pct / 100),
                    "sl_price": close_prices[symbol] * (1 - spec.sl_pct / 100),
                }
                for model_name in BASE_MODEL_NAMES:
                    pair_payload[f"{model_name}_score"] = float(
                        record[f"{model_name}_score"]
                    )
                prediction_updates[symbol]["pairs"][spec.name] = pair_payload

        for symbol, candle in finalized_candles.items():
            self._states[symbol].catch_up(self._one_row_frame(candle))

        duration = time.perf_counter() - cycle_started
        completed_at = datetime.now(tz=UTC).isoformat()
        last_candle_time = max(candle_times.values())
        with self._lock:
            self._predictions.update(prediction_updates)
            self._status.update(
                {
                    "phase": "ready",
                    "message": "Latest completed-candle predictions are ready.",
                    "running": False,
                    "last_completed_at": completed_at,
                    "last_duration_seconds": duration,
                    "last_candle_time": last_candle_time,
                    "symbols_predicted": len(successful_symbols),
                    "last_errors": cycle_errors,
                    "last_missing": latest.missing,
                    "nonfinite_fills": nonfinite_fills,
                    "nonfinite_details": nonfinite_details,
                }
            )
        self._persist()
        if self.publication_callback is not None:
            try:
                self.publication_callback(
                    copy.deepcopy(prediction_updates),
                    datetime.fromisoformat(completed_at),
                )
            except Exception:
                self.logger.exception(
                    "Prediction publication callback failed; snapshot retained."
                )
        self.logger.info(
            "Live prediction cycle produced %d rows in %.2fs",
            len(successful_symbols),
            duration,
        )
        return True

    def _load_persisted_predictions(self) -> None:
        if not self.state_path.exists():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
            predictions = payload.get("predictions", {})
            if isinstance(predictions, dict):
                self._predictions = predictions
                self._status["symbols_predicted"] = len(predictions)
                self._status["last_completed_at"] = payload.get("created_at")
                self._status["message"] = (
                    "Showing the last saved prediction snapshot while starting."
                )
                self._state_mtime_ns = self.state_path.stat().st_mtime_ns
        except (OSError, json.JSONDecodeError):
            self.logger.warning("Could not read saved live prediction snapshot")

    def _refresh_external_snapshot(self) -> None:
        """Reload a snapshot written by the separate prediction container.

        Web processes do not run inference. They read the worker's atomically
        replaced snapshot from a shared read-only volume, refreshing only when
        its modification time changes.
        """
        thread = self._thread
        if thread is not None and thread.is_alive():
            return
        try:
            modified_at = self.state_path.stat().st_mtime_ns
        except OSError:
            return
        if modified_at == self._state_mtime_ns:
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.logger.warning("Could not refresh external prediction snapshot")
            return
        predictions = payload.get("predictions")
        status = payload.get("status")
        if not isinstance(predictions, dict) or not isinstance(status, dict):
            self.logger.warning("External prediction snapshot has invalid shape")
            return
        with self._lock:
            self._predictions = predictions
            self._status.update(status)
            self._status["symbols_predicted"] = len(predictions)
            self._state_mtime_ns = modified_at

    def _persist(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        with self._lock:
            payload = {
                "created_at": self._status.get("last_completed_at"),
                "status": self._status,
                "predictions": self._predictions,
            }
            serialized = json.dumps(payload, indent=2, ensure_ascii=True)
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(self.state_path)
        try:
            self._state_mtime_ns = self.state_path.stat().st_mtime_ns
        except OSError:  # pragma: no cover - persistence already succeeded
            self._state_mtime_ns = None


_service_lock = threading.Lock()
_service: LivePredictionService | None = None


def get_live_prediction_service(
    project_root: str | Path | None = None,
    state_path: str | Path | None = None,
    logger: logging.Logger | None = None,
    symbols: list[str] | tuple[str, ...] | None = None,
    publication_callback: Callable[
        [dict[str, dict[str, object]], datetime],
        None,
    ]
    | None = None,
    symbol_source: Callable[[], list[str] | tuple[str, ...]] | None = None,
) -> LivePredictionService:
    global _service
    with _service_lock:
        if _service is None:
            _service = LivePredictionService(
                project_root=project_root,
                state_path=state_path,
                logger=logger,
                symbols=symbols,
                publication_callback=publication_callback,
                symbol_source=symbol_source,
            )
            atexit.register(_service.stop)
        return _service


def reset_live_prediction_service() -> None:
    global _service
    with _service_lock:
        if _service is not None:
            _service.stop()
        _service = None
