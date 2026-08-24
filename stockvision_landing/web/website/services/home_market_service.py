"""Cached real-market snapshots for the public StockVision home page.

Only the instruments declared in :data:`HOME_INSTRUMENTS` can reach the
market-data provider. The service never substitutes example prices: it returns
the last successfully fetched real snapshot as explicitly stale, or a typed
unavailable presentation when no trustworthy provider data exists.
"""

from __future__ import annotations

import copy
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping
from zoneinfo import ZoneInfo

import pandas as pd
from flask import current_app, has_app_context

from .live_prediction_service import (
    get_live_prediction_service,
    prediction_is_buy,
    signal_display_score,
)

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - production requirements install it
    yf = None


ISRAEL_TIMEZONE = ZoneInfo("Asia/Jerusalem")
HOME_MARKET_PERIOD = "3mo"
HOME_MARKET_INTERVAL = "1d"
HOME_MARKET_CACHE_TTL_SECONDS = 5 * 60
HOME_MARKET_MIN_CACHE_TTL_SECONDS = 1
HOME_MARKET_MAX_CACHE_TTL_SECONDS = 24 * 60 * 60
HOME_MARKET_FAILURE_RETRY_SECONDS = 60
HOME_MARKET_MAX_STALE_SECONDS = 24 * 60 * 60
HOME_MARKET_MAX_SOURCE_AGE_DAYS = 7
HOME_PREDICTION_MAX_AGE_SECONDS = 15 * 60
HOME_CHART_WIDTH = 720.0
HOME_CHART_HEIGHT = 210.0
HOME_SPARK_WIDTH = 118.0
HOME_SPARK_HEIGHT = 28.0


@dataclass(frozen=True)
class HomeInstrument:
    """Describe one provider ticker approved for public-home rendering.

    :param ticker: Exact Yahoo Finance ticker sent to the provider.
    :param label: User-facing instrument name.
    :param unit: Optional unit displayed beside its last value.
    :return: Immutable allowlist record.
    """

    ticker: str
    label: str
    unit: str = ""


HOME_INSTRUMENTS = (
    HomeInstrument("AAPL", "Apple Inc.", "USD"),
    HomeInstrument("^IXIC", "NASDAQ"),
    HomeInstrument("^GSPC", "S&P 500"),
    HomeInstrument("^DJI", "DOW JONES"),
    HomeInstrument("BTC-USD", "Bitcoin", "USD"),
    HomeInstrument("^VIX", "VIX"),
)
HOME_TICKERS = tuple(instrument.ticker for instrument in HOME_INSTRUMENTS)
MARKET_STRIP_INSTRUMENTS = HOME_INSTRUMENTS[1:]


class HomeMarketDataUnavailableError(RuntimeError):
    """Raised when a provider response contains no usable allowlisted data."""


_CACHE_LOCK = threading.Lock()
_cached_snapshot: dict[str, object] | None = None
_cached_success_monotonic: float | None = None
_retry_after_monotonic = 0.0


def get_home_market_snapshot() -> dict[str, object]:
    """Return a fresh, cached, stale, or unavailable public-market snapshot.

    A single lock protects refreshes so simultaneous home requests cannot fan
    out into duplicate provider calls. Fresh cache entries are returned for
    five minutes. During a transient provider failure, a previously successful
    real snapshot may be shown for at most 24 hours and is clearly marked stale.

    :return: Detached template context containing AAPL details and five market
        cards. No example or fabricated financial values are ever returned.
    """
    global _cached_snapshot
    global _cached_success_monotonic
    global _retry_after_monotonic

    monotonic_now = time.monotonic()
    cached = _fresh_cached_snapshot(monotonic_now)
    if cached is not None:
        return cached

    with _CACHE_LOCK:
        monotonic_now = time.monotonic()
        cached = _fresh_cached_snapshot(monotonic_now)
        if cached is not None:
            return cached
        if monotonic_now < _retry_after_monotonic:
            return _fallback_snapshot(monotonic_now)

        try:
            batch = _download_allowlisted_history()
            snapshot = _build_snapshot(batch, datetime.now(timezone.utc))
        except Exception as exc:  # provider/library failures are fail-soft here
            _retry_after_monotonic = (
                monotonic_now + HOME_MARKET_FAILURE_RETRY_SECONDS
            )
            _log_provider_failure(exc)
            return _fallback_snapshot(monotonic_now)

        _cached_snapshot = copy.deepcopy(snapshot)
        _cached_success_monotonic = monotonic_now
        _retry_after_monotonic = monotonic_now
        return copy.deepcopy(snapshot)


def unavailable_home_market_snapshot() -> dict[str, object]:
    """Build a non-numeric home context for disabled or unavailable data.

    This public helper lets tests and deliberately network-disabled runtimes
    render the complete page without accidentally contacting Yahoo Finance.

    :return: Home-market context whose hero, prediction, and cards explicitly
        report that current provider data is unavailable.
    """
    return {
        "state": "unavailable",
        "provider": "Yahoo Finance",
        "notice": "נתוני השוק אינם זמינים כרגע. נסו לרענן מאוחר יותר.",
        "fetched_at": None,
        "fetched_at_display": None,
        "cache_hit": False,
        "hero": _unavailable_hero(),
        "market_items": [
            _unavailable_market_item(instrument)
            for instrument in MARKET_STRIP_INSTRUMENTS
        ],
    }


def clear_home_market_cache() -> None:
    """Reset process-local home-market state for deterministic test isolation.

    :return: Nothing. The next enabled request attempts one provider refresh.
    """
    global _cached_snapshot
    global _cached_success_monotonic
    global _retry_after_monotonic

    with _CACHE_LOCK:
        _cached_snapshot = None
        _cached_success_monotonic = None
        _retry_after_monotonic = 0.0


def _configured_cache_ttl_seconds() -> int:
    """Read and validate the configured process-local market-cache duration.

    Values are type-checked before trimming or integer conversion and must be
    between one second and 24 hours. Invalid configuration fails safely to the
    documented 300-second default rather than disabling refreshes or raising on
    the public home route.

    :return: Valid cache TTL in whole seconds.
    """
    configured: object = HOME_MARKET_CACHE_TTL_SECONDS
    if has_app_context():
        configured = current_app.config.get(
            "HOME_MARKET_CACHE_TTL_SECONDS",
            HOME_MARKET_CACHE_TTL_SECONDS,
        )

    parsed: int | None = None
    if isinstance(configured, int) and not isinstance(configured, bool):
        parsed = configured
    elif isinstance(configured, str):
        normalized = configured.strip()
        if normalized.isdecimal():
            parsed = int(normalized)

    if (
        parsed is not None
        and HOME_MARKET_MIN_CACHE_TTL_SECONDS
        <= parsed
        <= HOME_MARKET_MAX_CACHE_TTL_SECONDS
    ):
        return parsed
    if has_app_context():
        current_app.logger.warning(
            "Invalid HOME_MARKET_CACHE_TTL_SECONDS; using %s seconds.",
            HOME_MARKET_CACHE_TTL_SECONDS,
        )
    return HOME_MARKET_CACHE_TTL_SECONDS


def _fresh_cached_snapshot(monotonic_now: float) -> dict[str, object] | None:
    """Return a detached fresh cache entry when its TTL has not elapsed.

    :param monotonic_now: Current monotonic clock value in seconds.
    :return: Cached snapshot marked as a cache hit, or ``None`` when expired.
    """
    if _cached_snapshot is None or _cached_success_monotonic is None:
        return None
    if (
        monotonic_now - _cached_success_monotonic
        >= _configured_cache_ttl_seconds()
    ):
        return None
    snapshot = copy.deepcopy(_cached_snapshot)
    snapshot["cache_hit"] = True
    return snapshot


def _fallback_snapshot(monotonic_now: float) -> dict[str, object]:
    """Return bounded stale real data or an explicit unavailable context.

    :param monotonic_now: Current monotonic clock value in seconds.
    :return: Stale cached snapshot when still trustworthy, otherwise a context
        containing no financial numbers.
    """
    if _cached_snapshot is None or _cached_success_monotonic is None:
        return unavailable_home_market_snapshot()
    cache_age = monotonic_now - _cached_success_monotonic
    if cache_age > HOME_MARKET_MAX_STALE_SECONDS:
        return unavailable_home_market_snapshot()
    snapshot = copy.deepcopy(_cached_snapshot)
    snapshot["state"] = "stale"
    snapshot["cache_hit"] = True
    snapshot["notice"] = (
        "העדכון החי נכשל זמנית. מוצגים נתוני השוק האמיתיים האחרונים שנשמרו."
    )
    _mark_available_entries_stale(snapshot)
    return snapshot


def _download_allowlisted_history() -> pd.DataFrame:
    """Download one batched history frame for the fixed public allowlist.

    :return: Yahoo Finance multi-instrument history for exactly
        :data:`HOME_TICKERS`.
    :raises HomeMarketDataUnavailableError: If yfinance is absent or returns an
        empty/non-frame response.
    """
    if yf is None:
        raise HomeMarketDataUnavailableError("yfinance is not installed.")
    batch = yf.download(
        tickers=list(HOME_TICKERS),
        period=HOME_MARKET_PERIOD,
        interval=HOME_MARKET_INTERVAL,
        group_by="ticker",
        auto_adjust=False,
        progress=False,
        threads=False,
        timeout=10,
    )
    if not isinstance(batch, pd.DataFrame) or batch.empty:
        raise HomeMarketDataUnavailableError(
            "Yahoo Finance returned no allowlisted market rows."
        )
    return batch


def _build_snapshot(
    batch: pd.DataFrame,
    fetched_at: datetime,
) -> dict[str, object]:
    """Convert one provider batch into the detached home template contract.

    :param batch: Raw multi-ticker Yahoo Finance history frame.
    :param fetched_at: Aware UTC time at which the provider request completed.
    :return: Home context with independently available hero and market cards.
    :raises HomeMarketDataUnavailableError: If all allowlisted frames are empty
        or malformed.
    """
    frames = {
        ticker: _extract_instrument_frame(batch, ticker)
        for ticker in HOME_TICKERS
    }
    available_count = sum(not frame.empty for frame in frames.values())
    if available_count == 0:
        raise HomeMarketDataUnavailableError(
            "Yahoo Finance returned no usable allowlisted prices."
        )

    normalized_fetch_time = _coerce_datetime(fetched_at)
    hero = _build_hero(frames["AAPL"], normalized_fetch_time)
    market_items = [
        _build_market_item(
            instrument,
            frames[instrument.ticker],
            normalized_fetch_time,
        )
        for instrument in MARKET_STRIP_INSTRUMENTS
    ]
    has_stale_market_data = bool(
        (hero.get("available") and hero.get("is_stale"))
        or any(item.get("available") and item.get("is_stale") for item in market_items)
    )
    if available_count < len(HOME_TICKERS):
        state = "partial"
    elif has_stale_market_data:
        state = "stale"
    else:
        state = "fresh"
    notice = None
    if state == "partial":
        notice = (
            "חלק מנתוני השוק אינם זמינים כרגע; נתונים ישנים מסומנים "
            "ולא מוצגים ערכי דוגמה."
        )
    elif state == "stale":
        notice = "נתוני הסגירה אמיתיים אך תאריך המסחר האחרון ישן מהצפוי."
    return {
        "state": state,
        "provider": "Yahoo Finance",
        "notice": notice,
        "fetched_at": normalized_fetch_time.isoformat(),
        "fetched_at_display": _format_israel_time(normalized_fetch_time),
        "cache_hit": False,
        "hero": hero,
        "market_items": market_items,
    }


def _extract_instrument_frame(batch: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Extract and validate one exact allowlisted ticker from a provider batch.

    The parser accepts both ticker-first and field-first yfinance MultiIndex
    layouts. Close values must be finite and positive; malformed rows are
    discarded instead of being coerced into numeric placeholders.

    :param batch: Raw provider frame containing one or more instruments.
    :param ticker: Exact allowlisted ticker to select.
    :return: Chronological frame with normalized ``close`` and ``volume``
        columns, or an empty frame when that ticker has no trustworthy rows.
    """
    if not isinstance(batch, pd.DataFrame) or batch.empty:
        return pd.DataFrame(columns=["close", "volume"])

    selected: pd.DataFrame | None = None
    if isinstance(batch.columns, pd.MultiIndex):
        for level in range(batch.columns.nlevels):
            level_values = {str(value) for value in batch.columns.get_level_values(level)}
            if ticker in level_values:
                selected = batch.xs(
                    ticker,
                    axis=1,
                    level=level,
                    drop_level=True,
                ).copy()
                break
    elif len(HOME_TICKERS) == 1:  # defensive support for single-ticker frames
        selected = batch.copy()

    if selected is None or selected.empty:
        return pd.DataFrame(columns=["close", "volume"])
    if isinstance(selected, pd.Series):
        selected = selected.to_frame()

    normalized_columns: dict[object, str] = {}
    for column in selected.columns:
        raw_name = column[-1] if isinstance(column, tuple) else column
        normalized_columns[column] = str(raw_name).strip().lower().replace(" ", "_")
    selected = selected.rename(columns=normalized_columns)
    if "close" not in selected.columns:
        return pd.DataFrame(columns=["close", "volume"])

    close = pd.to_numeric(selected["close"], errors="coerce")
    volume = (
        pd.to_numeric(selected["volume"], errors="coerce")
        if "volume" in selected.columns
        else pd.Series(index=selected.index, dtype=float)
    )
    normalized = pd.DataFrame(
        {
            "close": close.to_numpy(),
            "volume": volume.to_numpy(),
        },
        index=pd.to_datetime(selected.index, errors="coerce", utc=True),
    )
    normalized = normalized[~normalized.index.isna()]
    normalized = normalized[
        normalized["close"].map(
            lambda value: _is_finite_number(value) and float(value) > 0
        )
    ]
    normalized.loc[
        ~normalized["volume"].map(
            lambda value: _is_finite_number(value) and float(value) >= 0
        ),
        "volume",
    ] = math.nan
    return normalized.sort_index().loc[lambda frame: ~frame.index.duplicated(keep="last")]


def _build_hero(
    frame: pd.DataFrame,
    fetched_at: datetime,
) -> dict[str, object]:
    """Build the real AAPL price, chart, indicators, and model presentation.

    :param frame: Validated chronological AAPL close and volume history.
    :param fetched_at: Aware time used to detect unexpectedly old provider rows.
    :return: Hero dictionary with explicit availability and no numeric defaults.
    """
    if frame.empty:
        return _unavailable_hero()

    close = frame["close"].astype(float)
    latest = float(close.iloc[-1])
    previous = float(close.iloc[-2]) if len(close) > 1 else None
    change, change_pct = _calculate_change(latest, previous)
    chart_values = close.tail(80).tolist()
    chart_min = min(chart_values)
    chart_max = max(chart_values)
    chart_middle = (chart_min + chart_max) / 2
    as_of, as_of_display = _format_market_date(frame.index[-1])
    is_stale = _market_date_is_stale(frame.index[-1], fetched_at)
    return {
        "available": True,
        "state": "stale" if is_stale else "fresh",
        "is_stale": is_stale,
        "symbol": "AAPL",
        "company_name": "Apple Inc.",
        "exchange": "NASDAQ",
        "unit": "USD",
        "price": latest,
        "price_display": _format_market_value(latest),
        "change": change,
        "change_pct": change_pct,
        "change_display": _format_change(change, change_pct),
        "change_class": _change_class(change),
        "as_of": as_of,
        "as_of_display": as_of_display,
        "chart_points": _series_to_svg_points(
            chart_values,
            HOME_CHART_WIDTH,
            HOME_CHART_HEIGHT,
        ),
        "chart_class": _change_class(latest - float(close.iloc[0])),
        "chart_high_display": _format_market_value(chart_max),
        "chart_middle_display": _format_market_value(chart_middle),
        "chart_low_display": _format_market_value(chart_min),
        "metrics": _build_hero_metrics(frame),
        "prediction": _build_prediction_summary(),
    }


def _build_market_item(
    instrument: HomeInstrument,
    frame: pd.DataFrame,
    fetched_at: datetime,
) -> dict[str, object]:
    """Build one real market-strip item from validated provider history.

    :param instrument: Allowlisted instrument metadata.
    :param frame: Chronological close history for that exact ticker.
    :param fetched_at: Aware time used to detect unexpectedly old provider rows.
    :return: Available card with actual values, or an explicit unavailable card.
    """
    if frame.empty:
        return _unavailable_market_item(instrument)
    close = frame["close"].astype(float)
    latest = float(close.iloc[-1])
    previous = float(close.iloc[-2]) if len(close) > 1 else None
    change, change_pct = _calculate_change(latest, previous)
    as_of, as_of_display = _format_market_date(frame.index[-1])
    is_stale = _market_date_is_stale(frame.index[-1], fetched_at)
    return {
        "available": True,
        "state": "stale" if is_stale else "fresh",
        "is_stale": is_stale,
        "ticker": instrument.ticker,
        "label": instrument.label,
        "unit": instrument.unit,
        "value": latest,
        "value_display": _format_market_value(latest),
        "change": change,
        "change_pct": change_pct,
        "change_display": _format_change(change, change_pct),
        "change_class": _change_class(change),
        "as_of": as_of,
        "as_of_display": as_of_display,
        "chart_points": _series_to_svg_points(
            close.tail(20).tolist(),
            HOME_SPARK_WIDTH,
            HOME_SPARK_HEIGHT,
        ),
    }


def _build_hero_metrics(frame: pd.DataFrame) -> list[dict[str, object]]:
    """Calculate RSI, MACD, SMA-20, and volume from real AAPL rows.

    :param frame: Validated chronological AAPL close and volume history.
    :return: Four metric dictionaries, each independently unavailable when its
        calculation lacks enough trustworthy rows.
    """
    close = frame["close"].astype(float)
    rsi = _rsi_series(close)
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(
        span=26,
        adjust=False,
    ).mean()
    sma_20 = close.rolling(window=20, min_periods=20).mean()
    volume = pd.to_numeric(frame["volume"], errors="coerce")
    latest_close = float(close.iloc[-1])
    latest_sma = _latest_finite_value(sma_20)

    return [
        _metric_context(
            label="RSI 14",
            series=rsi,
            formatter=lambda value: f"{value:.1f}",
            description=_rsi_description(_latest_finite_value(rsi)),
            status_class="accent-purple",
            spark_class="spark-purple",
        ),
        _metric_context(
            label="MACD",
            series=macd,
            formatter=lambda value: f"{value:,.2f}",
            description=_direction_description(_latest_finite_value(macd)),
            status_class=_change_class(_latest_finite_value(macd)),
            spark_class="spark-green",
        ),
        _metric_context(
            label="SMA 20",
            series=sma_20,
            formatter=_format_market_value,
            description=_average_description(latest_close, latest_sma),
            status_class=(
                _change_class(latest_close - latest_sma)
                if latest_sma is not None
                else "muted"
            ),
            spark_class="spark-blue",
        ),
        _metric_context(
            label="Volume",
            series=volume,
            formatter=_format_compact_number,
            description="נפח המסחר ביום האחרון",
            status_class="accent-blue",
            spark_class="spark-amber",
            require_latest=True,
        ),
    ]


def _metric_context(
    *,
    label: str,
    series: pd.Series,
    formatter: object,
    description: str,
    status_class: str,
    spark_class: str,
    require_latest: bool = False,
) -> dict[str, object]:
    """Build one metric card only when its latest calculated value is finite.

    :param label: User-facing metric label.
    :param series: Historical calculated values used for the value and sparkline.
    :param formatter: Callable converting one finite float to display text.
    :param description: Data-derived or factual metric explanation.
    :param status_class: CSS class for the explanation text.
    :param spark_class: CSS class selecting the sparkline color.
    :param require_latest: Whether a missing newest row must make the card
        unavailable rather than reusing an older finite value.
    :return: Available or explicitly unavailable metric-card context.
    """
    finite_values = _finite_values(series.tolist())
    if require_latest:
        newest = series.iloc[-1] if len(series) else None
        latest = float(newest) if _is_finite_number(newest) else None
    else:
        latest = finite_values[-1] if finite_values else None
    if latest is None or not callable(formatter):
        return {
            "label": label,
            "available": False,
            "value": None,
            "value_display": "לא זמין",
            "description": "אין מספיק נתוני שוק לחישוב.",
            "status_class": "muted",
            "spark_class": spark_class,
            "chart_points": "",
        }
    return {
        "label": label,
        "available": True,
        "value": latest,
        "value_display": formatter(latest),
        "description": description,
        "status_class": status_class,
        "spark_class": spark_class,
        "chart_points": _series_to_svg_points(
            finite_values[-30:],
            HOME_SPARK_WIDTH,
            HOME_SPARK_HEIGHT,
        ),
    }


def _build_prediction_summary() -> dict[str, object]:
    """Build a real AAPL model recommendation from the worker snapshot.

    The highest threshold-relative BUY score is preferred; when no scenario is
    a BUY, the highest scored scenario is shown as WAIT. Every strategy maps
    its own cutoff to 50%, making this stock-level comparison meaningful.
    Missing or malformed worker state is reported as unavailable rather than
    assigned a confidence value.

    :return: Prediction label, threshold-relative signal strength, and
        generation time, or an explicit unavailable dictionary.
    """
    unavailable = _unavailable_prediction()
    try:
        snapshot = get_live_prediction_service().symbol_snapshot("AAPL")
    except Exception as exc:  # a prediction outage must not break the home page
        _log_provider_failure(exc, source="prediction snapshot")
        return unavailable
    if not isinstance(snapshot, Mapping):
        return unavailable
    pairs = snapshot.get("pairs")
    if not isinstance(pairs, Mapping):
        return unavailable

    candidates: list[tuple[float, bool]] = []
    for pair in pairs.values():
        if not isinstance(pair, Mapping):
            continue
        score = signal_display_score(
            pair.get("meta_score"),
            pair.get("cutoff"),
        )
        if score is None:
            continue
        candidates.append(
            (
                score,
                prediction_is_buy(
                    pair.get("meta_score"),
                    pair.get("cutoff"),
                ),
            )
        )
    if not candidates:
        return unavailable
    buy_candidates = [candidate for candidate in candidates if candidate[1]]
    score, is_buy = max(buy_candidates or candidates, key=lambda item: item[0])
    generated_at = _optional_datetime(snapshot.get("generated_at"))
    if generated_at is None:
        return unavailable
    is_stale = _prediction_result_is_stale(generated_at)
    score_pct = score * 100
    return {
        "available": True,
        "state": "stale" if is_stale else "fresh",
        "is_stale": is_stale,
        "signal": "BUY" if is_buy else "WAIT",
        "label": "קנייה" if is_buy else "המתנה",
        "signal_class": "positive" if is_buy else "muted",
        "confidence": score,
        "confidence_pct": score_pct,
        "confidence_display": f"{score_pct:.1f}%",
        "confidence_angle": round(score * 360, 2),
        "generated_at": generated_at.isoformat(),
        "generated_at_display": _format_israel_time(generated_at),
    }


def _unavailable_hero() -> dict[str, object]:
    """Return the complete AAPL hero contract without financial numbers.

    :return: Explicitly unavailable hero context safe for direct template use.
    """
    return {
        "available": False,
        "state": "unavailable",
        "is_stale": False,
        "symbol": "AAPL",
        "company_name": "Apple Inc.",
        "exchange": "NASDAQ",
        "unit": "USD",
        "price": None,
        "price_display": "לא זמין",
        "change": None,
        "change_pct": None,
        "change_display": "לא זמין",
        "change_class": "muted",
        "as_of": None,
        "as_of_display": None,
        "chart_points": "",
        "chart_class": "muted",
        "chart_high_display": None,
        "chart_middle_display": None,
        "chart_low_display": None,
        "metrics": [
            {
                "label": label,
                "available": False,
                "value": None,
                "value_display": "לא זמין",
                "description": "אין מספיק נתוני שוק לחישוב.",
                "status_class": "muted",
                "spark_class": spark_class,
                "chart_points": "",
            }
            for label, spark_class in (
                ("RSI 14", "spark-purple"),
                ("MACD", "spark-green"),
                ("SMA 20", "spark-blue"),
                ("Volume", "spark-amber"),
            )
        ],
        "prediction": _unavailable_prediction(),
    }


def _unavailable_prediction() -> dict[str, object]:
    """Return a prediction presentation with no fabricated confidence score.

    :return: Complete unavailable prediction dictionary.
    """
    return {
        "available": False,
        "state": "unavailable",
        "is_stale": False,
        "signal": None,
        "label": "לא זמין",
        "signal_class": "muted",
        "confidence": None,
        "confidence_pct": None,
        "confidence_display": "לא זמין",
        "confidence_angle": None,
        "generated_at": None,
        "generated_at_display": None,
    }


def _unavailable_market_item(
    instrument: HomeInstrument,
) -> dict[str, object]:
    """Return one complete market card without a numeric fallback.

    :param instrument: Allowlisted metadata retained in the unavailable card.
    :return: Explicitly unavailable market-card dictionary.
    """
    return {
        "available": False,
        "state": "unavailable",
        "is_stale": False,
        "ticker": instrument.ticker,
        "label": instrument.label,
        "unit": instrument.unit,
        "value": None,
        "value_display": "לא זמין",
        "change": None,
        "change_pct": None,
        "change_display": "לא זמין",
        "change_class": "muted",
        "as_of": None,
        "as_of_display": None,
        "chart_points": "",
    }


def _mark_available_entries_stale(snapshot: dict[str, object]) -> None:
    """Mark every available nested value as stale without changing its data.

    :param snapshot: Detached snapshot mutated only for stale presentation.
    :return: Nothing. Available hero, prediction, and cards are marked in place.
    """
    hero = snapshot.get("hero")
    if isinstance(hero, dict) and hero.get("available"):
        hero["state"] = "stale"
        hero["is_stale"] = True
        prediction = hero.get("prediction")
        if isinstance(prediction, dict) and prediction.get("available"):
            prediction["state"] = "stale"
            prediction["is_stale"] = True
    market_items = snapshot.get("market_items")
    if isinstance(market_items, list):
        for item in market_items:
            if isinstance(item, dict) and item.get("available"):
                item["state"] = "stale"
                item["is_stale"] = True


def _calculate_change(
    latest: float,
    previous: float | None,
) -> tuple[float | None, float | None]:
    """Calculate an absolute and percentage change from two real closes.

    :param latest: Latest validated positive close.
    :param previous: Previous validated close, when present.
    :return: Absolute and percentage change, or two ``None`` values when the
        previous close is unavailable or zero.
    """
    if previous in (None, 0):
        return None, None
    change = latest - previous
    return change, change / previous * 100


def _format_change(
    change: float | None,
    change_pct: float | None,
) -> str:
    """Format a real price change without inventing missing values.

    :param change: Absolute price change.
    :param change_pct: Percentage price change.
    :return: Signed display text, or Hebrew unavailable text.
    """
    if change is None or change_pct is None:
        return "לא זמין"
    return f"{change:+,.2f} ({change_pct:+.2f}%)"


def _change_class(value: object) -> str:
    """Map a finite signed value to a positive, negative, or muted CSS class.

    :param value: Candidate signed numeric value.
    :return: ``positive``, ``negative``, or ``muted``.
    """
    if not _is_finite_number(value) or float(value) == 0:
        return "muted"
    return "positive" if float(value) > 0 else "negative"


def _format_market_value(value: float) -> str:
    """Format one validated market value with grouping and two decimals.

    :param value: Finite provider or calculated numeric value.
    :return: Grouped decimal display text.
    """
    return f"{value:,.2f}"


def _format_compact_number(value: float) -> str:
    """Format one real volume value in compact K/M/B notation.

    :param value: Finite non-negative volume.
    :return: Compact user-facing volume text.
    """
    absolute = abs(value)
    if absolute >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if absolute >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if absolute >= 1_000:
        return f"{value / 1_000:.2f}K"
    return f"{value:,.0f}"


def _series_to_svg_points(
    values: list[object],
    width: float,
    height: float,
) -> str:
    """Normalize real numeric history into responsive SVG polyline coordinates.

    Coordinates describe only supplied provider/calculated values. A flat real
    series is centered vertically; missing data returns an empty string.

    :param values: Chronological candidate values.
    :param width: SVG drawing width.
    :param height: SVG drawing height.
    :return: Space-separated ``x,y`` points, or an empty string.
    """
    finite = _finite_values(values)
    if not finite:
        return ""
    minimum = min(finite)
    maximum = max(finite)
    spread = maximum - minimum
    denominator = max(len(finite) - 1, 1)
    coordinates = []
    for index, value in enumerate(finite):
        x_value = width * index / denominator
        y_value = (
            height / 2
            if spread == 0
            else height - ((value - minimum) / spread * height)
        )
        coordinates.append(f"{x_value:.2f},{y_value:.2f}")
    return " ".join(coordinates)


def _finite_values(values: list[object]) -> list[float]:
    """Return finite floats while preserving the input order.

    :param values: Candidate numeric sequence.
    :return: Ordered finite float values with invalid entries removed.
    """
    return [float(value) for value in values if _is_finite_number(value)]


def _latest_finite_value(series: pd.Series) -> float | None:
    """Return the most recent finite value from a pandas series.

    :param series: Chronological candidate numeric values.
    :return: Latest finite float, or ``None`` when no valid value exists.
    """
    values = _finite_values(series.tolist())
    return values[-1] if values else None


def _rsi_series(close: pd.Series, window: int = 14) -> pd.Series:
    """Calculate Wilder-style RSI history from real closing prices.

    :param close: Chronological validated closing-price series.
    :param window: Positive smoothing period, defaulting to 14 observations.
    :return: RSI series with unavailable leading observations left as ``NaN``.
    """
    delta = close.diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)
    average_gain = gains.ewm(
        alpha=1 / window,
        adjust=False,
        min_periods=window,
    ).mean()
    average_loss = losses.ewm(
        alpha=1 / window,
        adjust=False,
        min_periods=window,
    ).mean()
    relative_strength = average_gain / average_loss.replace(0, math.nan)
    rsi = 100 - (100 / (1 + relative_strength))
    rsi = rsi.mask((average_loss == 0) & (average_gain > 0), 100.0)
    return rsi.mask((average_loss == 0) & (average_gain == 0), 50.0)


def _rsi_description(value: float | None) -> str:
    """Describe a calculated RSI value without treating it as code or advice.

    :param value: Latest calculated RSI, when available.
    :return: Hebrew overbought, oversold, neutral, or unavailable description.
    """
    if value is None:
        return "אין מספיק נתונים לחישוב."
    if value >= 70:
        return "אזור קניית יתר"
    if value <= 30:
        return "אזור מכירת יתר"
    return "טווח ניטרלי"


def _direction_description(value: float | None) -> str:
    """Describe the sign of a calculated indicator.

    :param value: Latest finite indicator value, when available.
    :return: Hebrew positive, negative, neutral, or unavailable description.
    """
    if value is None:
        return "אין מספיק נתונים לחישוב."
    if value > 0:
        return "חיובי"
    if value < 0:
        return "שלילי"
    return "ניטרלי"


def _average_description(
    latest_close: float,
    moving_average: float | None,
) -> str:
    """Describe a real close relative to its calculated moving average.

    :param latest_close: Latest validated close.
    :param moving_average: Latest SMA value, when enough rows exist.
    :return: Hebrew relative-position or unavailable description.
    """
    if moving_average is None:
        return "אין מספיק נתונים לחישוב."
    if latest_close > moving_average:
        return "המחיר מעל הממוצע"
    if latest_close < moving_average:
        return "המחיר מתחת לממוצע"
    return "המחיר שווה לממוצע"


def _is_finite_number(value: object) -> bool:
    """Return whether a value is a finite non-boolean real number.

    :param value: Untrusted provider or calculated value.
    :return: ``True`` only when safe conversion produces a finite float.
    """
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _coerce_datetime(value: object) -> datetime:
    """Convert a provider timestamp to an aware UTC datetime.

    :param value: pandas, string, or datetime timestamp value.
    :return: Timezone-aware UTC datetime.
    :raises ValueError: If the value cannot be parsed as a timestamp.
    """
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError("The market timestamp is invalid.")
    if timestamp.tzinfo is None:
        timestamp = timestamp.tz_localize(timezone.utc)
    else:
        timestamp = timestamp.tz_convert(timezone.utc)
    return timestamp.to_pydatetime()


def _optional_datetime(value: object) -> datetime | None:
    """Parse an optional timestamp without letting malformed state escape.

    :param value: Optional provider/worker timestamp.
    :return: Aware UTC datetime, or ``None`` for missing/malformed input.
    """
    if value is None:
        return None
    try:
        return _coerce_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _format_market_date(value: object) -> tuple[str, str]:
    """Format one daily provider bar as its calendar trading date.

    Yahoo's ``1d`` history indexes identify trading dates rather than exact
    close-time instants. Preserving that provider date avoids inventing an
    Israel ``02:00``/``03:00`` time by converting a synthetic midnight value.
    Genuine instants such as fetch and model-generation times continue through
    :func:`_format_israel_time`.

    :param value: Provider daily-index value accepted by ``pandas.Timestamp``.
    :return: ISO ``YYYY-MM-DD`` and display ``DD/MM/YYYY`` date strings.
    :raises ValueError: If the provider date is missing or cannot be parsed.
    """
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp):
        raise ValueError("The market trading date is invalid.")
    trading_date = timestamp.date()
    return trading_date.isoformat(), trading_date.strftime("%d/%m/%Y")


def _market_date_is_stale(value: object, fetched_at: datetime) -> bool:
    """Detect a daily provider row outside the accepted calendar-age window.

    Seven calendar days allow normal weekends and exchange holidays while
    preventing an old but syntactically valid provider frame from being called
    fresh. A future trading date is also stale because it cannot be a completed
    daily bar at the fetch instant.

    :param value: Provider daily-index value to compare.
    :param fetched_at: Aware instant when the provider response was received.
    :return: ``True`` for a future row or one older than seven calendar days.
    :raises ValueError: If either date cannot be parsed.
    """
    market_timestamp = pd.Timestamp(value)
    if pd.isna(market_timestamp):
        raise ValueError("The market trading date is invalid.")
    normalized_fetch_time = _coerce_datetime(fetched_at)
    age_days = (normalized_fetch_time.date() - market_timestamp.date()).days
    return age_days < 0 or age_days > HOME_MARKET_MAX_SOURCE_AGE_DAYS


def _prediction_result_is_stale(
    generated_at: datetime,
    reference_time: datetime | None = None,
) -> bool:
    """Detect a saved model result that is no longer current enough for home.

    :param generated_at: Aware generation instant from the worker snapshot.
    :param reference_time: Optional aware comparison instant used by tests;
        defaults to the current UTC time in normal runtime.
    :return: ``True`` when the result is over 15 minutes old or more than one
        minute in the future, otherwise ``False``.
    """
    normalized_generation_time = _coerce_datetime(generated_at)
    normalized_reference_time = _coerce_datetime(
        reference_time or datetime.now(tz=timezone.utc)
    )
    age_seconds = (
        normalized_reference_time - normalized_generation_time
    ).total_seconds()
    return age_seconds < -60 or age_seconds > HOME_PREDICTION_MAX_AGE_SECONDS


def _format_israel_time(value: datetime) -> str:
    """Format one aware timestamp in the Israel time zone.

    :param value: Aware timestamp representing provider or worker time.
    :return: ``DD/MM/YYYY HH:MM`` in ``Asia/Jerusalem``.
    """
    return value.astimezone(ISRAEL_TIMEZONE).strftime("%d/%m/%Y %H:%M")


def _log_provider_failure(
    exc: Exception,
    *,
    source: str = "Yahoo Finance",
) -> None:
    """Log one fail-soft home-data error without exposing it to visitors.

    :param exc: Caught provider or parsing exception.
    :param source: Short internal source name used in the log record.
    :return: Nothing. Logging is skipped outside a Flask application context.
    """
    if has_app_context():
        current_app.logger.warning(
            "Home market data from %s is unavailable: %s",
            source,
            exc,
        )
