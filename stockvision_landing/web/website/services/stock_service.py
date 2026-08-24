import hashlib
import json
import math
import os
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from flask import current_app, has_app_context

from . import time_service
from .live_prediction_service import (
    BASE_MODEL_NAMES,
    LIVE_PAIR_SPECS,
    calibrated_display_score,
    prediction_is_buy,
    signal_display_score,
)
from .live_prediction_service import get_live_prediction_service
from .symbol_service import get_active_symbols

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - handled gracefully at runtime
    yf = None

try:
    import plotly.graph_objects as go
    from plotly.io import to_html
    from plotly.subplots import make_subplots
except ImportError:  # pragma: no cover - handled gracefully at runtime
    go = None
    to_html = None
    make_subplots = None


CACHE_TTL_SECONDS = 5 * 60

VALID_RANGES = ("1d", "5d", "1mo", "3mo", "6mo", "1y", "5y", "max")
VALID_INTERVALS = ("5m", "1d", "1wk")
DEFAULT_RANGE = "6mo"

RANGE_OPTIONS = [
    {"value": "1d", "label": "1D"},
    {"value": "5d", "label": "5D"},
    {"value": "1mo", "label": "1M"},
    {"value": "3mo", "label": "3M"},
    {"value": "6mo", "label": "6M"},
    {"value": "1y", "label": "1Y"},
    {"value": "5y", "label": "5Y"},
    {"value": "max", "label": "MAX"},
]

DOUBLE_BOTTOM_STATES = ["Detected", "Waiting for Breakout", "Not Detected"]

FIBONACCI_FEATURES = [
    ("Golden Zone Breakout", "Golden Zone Breakout", "fibonacci-golden-zone-breakout"),
    ("In Golden Zone", "In Golden Zone", "fibonacci-in-golden-zone"),
    ("Golden Breakout Zone", "Golden Breakout Zone", "fibonacci-golden-breakout-zone"),
    ("Soft Zone", "Soft Zone", "fibonacci-soft-zone"),
    ("Soft Zone Breakout", "Soft Zone Breakout", "fibonacci-soft-zone-breakout"),
    ("Soft Breakout Zone", "Soft Breakout Zone", "fibonacci-soft-breakout-zone"),
]

COMPANY_NAMES = {
    "AAPL": "Apple Inc.",
    "GOOG": "Alphabet Inc.",
    "MSFT": "Microsoft Corporation",
    "NVDA": "NVIDIA Corporation",
    "TSLA": "Tesla, Inc.",
}


def normalize_symbol(symbol):
    cleaned = (symbol or "").strip().upper()
    return "".join(char for char in cleaned if char.isalnum() or char in ".-")


def get_stockdata_dir():
    env_dir = os.environ.get("STOCKDATA_DIR")
    candidates = []
    if env_dir:
        candidates.append(Path(env_dir))

    service_file = Path(__file__).resolve()
    parents = list(service_file.parents)
    if len(parents) > 4:
        candidates.append(parents[4] / "stockdata")
    if len(parents) > 3:
        candidates.append(parents[3] / "stockdata")
    candidates.extend([Path.cwd() / "stockdata", Path.cwd().parent / "stockdata"])

    for candidate in candidates:
        if candidate.exists() and candidate.is_dir():
            return candidate

    return candidates[0] if candidates else Path("stockdata")


def get_available_symbols():
    if has_app_context():
        return get_active_symbols()
    return sorted(get_live_prediction_service().symbols)


def local_csv_path(symbol):
    symbol = normalize_symbol(symbol)
    path = get_stockdata_dir() / f"{symbol}.csv"
    return path if path.exists() else None


def load_local_stock_data(symbol):
    path = local_csv_path(symbol)
    if not path:
        return pd.DataFrame()

    try:
        frame = pd.read_csv(path)
    except (OSError, pd.errors.ParserError):
        return pd.DataFrame()

    frame.columns = [str(column).strip() for column in frame.columns]
    if "date" in frame.columns:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True)
        frame = frame.dropna(subset=["date"]).sort_values("date")

    return frame


def latest_feature_row(frame):
    if frame.empty:
        return {}

    row = frame.iloc[-1].replace({np.nan: None}).to_dict()
    return {str(key): value for key, value in row.items()}


def get_default_interval(period):
    if period in ("1d", "5d"):
        return "5m"
    if period in ("5y", "max"):
        return "1wk"
    return "1d"


def normalize_range(period):
    return period if period in VALID_RANGES else DEFAULT_RANGE


def normalize_interval(interval):
    return interval if interval in VALID_INTERVALS else "1d"


def get_cache_dir():
    if has_app_context():
        cache_dir = Path(current_app.instance_path) / "cache"
    else:
        cache_dir = Path(__file__).resolve().parents[2] / "instance" / "cache"

    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def cache_path(symbol, period, interval):
    key = f"{normalize_symbol(symbol)}:{period}:{interval}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return get_cache_dir() / f"yfinance_{digest}.json"


def read_cached_history(symbol, period, interval):
    path = cache_path(symbol, period, interval)
    if not path.exists():
        return None

    if time.time() - path.stat().st_mtime > CACHE_TTL_SECONDS:
        return None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    return payload.get("candles")


def write_cached_history(symbol, period, interval, candles):
    path = cache_path(symbol, period, interval)
    payload = {
        "symbol": normalize_symbol(symbol),
        "range": period,
        "interval": interval,
        "created_at": datetime.utcnow().isoformat(timespec="seconds"),
        "candles": candles,
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log_warning(f"Could not write Yahoo Finance cache for {symbol}: {exc}")


def fetch_history(symbol, period=DEFAULT_RANGE, interval=None):
    symbol = normalize_symbol(symbol)
    period = normalize_range(period)
    interval = normalize_interval(interval or get_default_interval(period))

    local_candles = get_local_ohlc_candles(symbol, period)
    if local_candles and interval == "1d":
        return {
            "candles": local_candles,
            "source": "local",
            "error": None,
            "from_cache": False,
        }

    cached = read_cached_history(symbol, period, interval)
    if cached is not None:
        return {
            "candles": cached,
            "source": "yfinance_cache",
            "error": None,
            "from_cache": True,
        }

    if yf is None:
        return {
            "candles": [],
            "source": "none",
            "error": "yfinance is not installed.",
            "from_cache": False,
        }

    try:
        history = yf.Ticker(symbol).history(
            period=period,
            interval=interval,
            auto_adjust=False,
            actions=False,
        )
    except Exception as exc:  # yfinance can raise network/provider errors
        log_warning(f"Yahoo Finance fetch failed for {symbol}: {exc}")
        return {
            "candles": [],
            "source": "yfinance",
            "error": "לא ניתן היה לטעון נתוני מחיר מ-Yahoo Finance כרגע.",
            "from_cache": False,
        }

    candles = history_frame_to_candles(history)
    if candles:
        write_cached_history(symbol, period, interval, candles)

    return {
        "candles": candles,
        "source": "yfinance",
        "error": None if candles else "לא נמצאו נתוני מחיר זמינים.",
        "from_cache": False,
    }


def log_warning(message):
    if has_app_context():
        current_app.logger.warning(message)


def history_frame_to_candles(frame):
    if frame is None or frame.empty:
        return []

    frame = frame.reset_index()
    columns = {str(column).lower(): column for column in frame.columns}
    date_column = columns.get("datetime") or columns.get("date")
    required = {
        "open": columns.get("open"),
        "high": columns.get("high"),
        "low": columns.get("low"),
        "close": columns.get("close"),
    }
    if not date_column or any(column is None for column in required.values()):
        return []

    candles = []
    for _, row in frame.iterrows():
        open_price = safe_float(row[required["open"]])
        high_price = safe_float(row[required["high"]])
        low_price = safe_float(row[required["low"]])
        close_price = safe_float(row[required["close"]])
        if any(value is None for value in (open_price, high_price, low_price, close_price)):
            continue

        date_value = row[date_column]
        if hasattr(date_value, "to_pydatetime"):
            date_value = date_value.to_pydatetime()

        volume_column = columns.get("volume")
        candles.append(
            {
                "date": date_value.isoformat() if hasattr(date_value, "isoformat") else str(date_value),
                "open": open_price,
                "high": high_price,
                "low": low_price,
                "close": close_price,
                "volume": int(safe_float(row[volume_column]) or 0) if volume_column else 0,
            }
        )

    return candles


def get_local_ohlc_candles(symbol, period):
    frame = load_local_stock_data(symbol)
    if frame.empty:
        return []

    columns = {column.lower(): column for column in frame.columns}
    required = ("date", "open", "high", "low", "close")
    if any(column not in columns for column in required):
        return []

    candles = []
    for _, row in frame.iterrows():
        candle = {
            "date": row[columns["date"]].isoformat(),
            "open": safe_float(row[columns["open"]]),
            "high": safe_float(row[columns["high"]]),
            "low": safe_float(row[columns["low"]]),
            "close": safe_float(row[columns["close"]]),
            "volume": int(safe_float(row[columns.get("volume")]) or 0) if columns.get("volume") else 0,
        }
        if all(candle[key] is not None for key in ("open", "high", "low", "close")):
            candles.append(candle)

    return filter_candles_by_range(candles, period)


def filter_candles_by_range(candles, period):
    if not candles or period == "max":
        return candles

    days_by_period = {
        "1d": 1,
        "5d": 7,
        "1mo": 31,
        "3mo": 93,
        "6mo": 186,
        "1y": 366,
        "5y": 1830,
    }
    days = days_by_period.get(period)
    if not days:
        return candles

    frame = candles_to_frame(candles)
    if frame.empty:
        return candles

    max_date = frame["date"].max()
    cutoff = max_date - pd.Timedelta(days=days)
    filtered = frame[frame["date"] >= cutoff]
    return frame_to_candles(filtered)


def candles_to_frame(candles):
    if not candles:
        return pd.DataFrame()

    frame = pd.DataFrame(candles)
    for column in ("open", "high", "low", "close", "volume"):
        if column in frame.columns:
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True)
    frame = frame.dropna(subset=["date", "open", "high", "low", "close"])
    return frame.sort_values("date")


def frame_to_candles(frame):
    candles = []
    for _, row in frame.iterrows():
        candles.append(
            {
                "date": row["date"].isoformat(),
                "open": safe_float(row["open"]),
                "high": safe_float(row["high"]),
                "low": safe_float(row["low"]),
                "close": safe_float(row["close"]),
                "volume": int(safe_float(row.get("volume")) or 0),
            }
        )
    return candles


def build_stock_context(symbol, period=DEFAULT_RANGE):
    symbol = normalize_symbol(symbol)
    period = normalize_range(period)
    interval = get_default_interval(period)
    available_symbols = get_available_symbols()
    local_frame = load_local_stock_data(symbol)
    local_features = latest_feature_row(local_frame)

    chart_history = fetch_history(symbol, period, interval)
    candles = chart_history["candles"]

    latest_history = chart_history
    if interval != "1d" or len(candles) < 2:
        latest_history = fetch_history(symbol, "5d", "1d")

    indicator_candles = candles
    if period in ("1d", "5d", "1mo", "3mo", "6mo"):
        long_history = fetch_history(symbol, "1y", "1d")
        if long_history["candles"]:
            indicator_candles = long_history["candles"]

    indicators = calculate_indicators(indicator_candles or candles, local_features)
    price_summary = summarize_latest_price(latest_history["candles"] or candles)
    fibonacci_signal = build_fibonacci_signal(local_features)
    model_results = build_model_results(symbol, price_summary)
    prediction_status = get_live_prediction_service().status_snapshot()

    has_data = bool(candles) or not local_frame.empty
    error_message = None
    if not has_data:
        error_message = "לא נמצאו נתונים זמינים עבור הסימול הזה."

    data_notice = chart_history["error"]
    if not candles and not local_frame.empty:
        data_notice = "קיימים נתוני מאפיינים מקומיים, אך נתוני נרות לא זמינים כרגע."

    return {
        "symbol": symbol,
        "company_name": COMPANY_NAMES.get(symbol, symbol),
        "is_local_symbol": symbol in available_symbols,
        "available_symbols": available_symbols,
        "range": period,
        "interval": interval,
        "range_options": RANGE_OPTIONS,
        "candles": candles,
        "chart_html": build_candlestick_chart(symbol, candles),
        "price": price_summary,
        "model_results": model_results,
        "prediction_status": prediction_status,
        "indicators": indicators,
        "indicator_sections": build_indicator_sections(indicators, fibonacci_signal),
        "fibonacci_signal": fibonacci_signal,
        "data_source": describe_source(chart_history),
        "data_notice": data_notice,
        "error_message": error_message,
    }


def build_model_results(symbol, price_summary):
    """Build safe, comparable live-model presentation rows for one stock.

    :param symbol: Requested stock symbol whose worker snapshot is read.
    :param price_summary: Current price presentation retained for the caller's
        established contract.
    :return: One result per deployed strategy, with BUY derived from the raw
        meta score and strategy cutoff and a shared 50% signal boundary.
    """
    del price_summary
    snapshot = get_live_prediction_service().symbol_snapshot(symbol)
    snapshot_pairs = snapshot.get("pairs", {}) if snapshot else {}
    results = []
    base_labels = {
        "mlp": "MLP",
        "cnn": "CNN",
        "xgboost": "XGBoost",
        "gru": "GRU",
        "linear": "Linear",
    }

    for spec in LIVE_PAIR_SPECS:
        prediction = snapshot_pairs.get(spec.name)
        meta_score = safe_float(prediction.get("meta_score")) if prediction else None
        cutoff = safe_float(prediction.get("cutoff")) if prediction else None
        score = signal_display_score(meta_score, cutoff)
        precision_score = calibrated_display_score(
            meta_score,
            cutoff,
            spec.precision_at_cutoff,
        )
        entry_close = safe_float(prediction.get("entry_close")) if prediction else None
        tp_price = safe_float(prediction.get("tp_price")) if prediction else None
        sl_price = safe_float(prediction.get("sl_price")) if prediction else None
        is_buy = prediction_is_buy(meta_score, cutoff)
        signal = "BUY" if is_buy else ("WAIT" if prediction else "PENDING")
        base_scores = []
        for model_name in BASE_MODEL_NAMES:
            value = (
                safe_float(prediction.get(f"{model_name}_score"))
                if prediction
                else None
            )
            base_scores.append(
                {
                    "name": model_name,
                    "label": base_labels[model_name],
                    "value": value,
                    "display": f"{value * 100:.2f}%" if value is not None else "-",
                }
            )

        results.append(
            {
                "name": spec.name,
                "tp_pct": spec.tp_pct,
                "sl_pct": spec.sl_pct,
                "score": score,
                "score_pct": round(score * 100, 2) if score is not None else 0,
                "score_display": f"{score * 100:.2f}%" if score is not None else "-",
                "meta_score": meta_score,
                "meta_score_display": (
                    f"{meta_score * 100:.2f}%" if meta_score is not None else "-"
                ),
                "cutoff": cutoff,
                "cutoff_display": f"{cutoff * 100:.2f}%" if cutoff is not None else "-",
                "precision_at_cutoff": spec.precision_at_cutoff,
                "precision_at_cutoff_display": f"{spec.precision_at_cutoff * 100:.2f}%",
                "precision_score": precision_score,
                "precision_score_display": (
                    f"{precision_score * 100:.2f}%"
                    if precision_score is not None
                    else "-"
                ),
                "signal": signal,
                "signal_class": "positive" if is_buy else "muted",
                "pair_display": f"TP +{spec.tp_pct:g}% / SL -{spec.sl_pct:g}%",
                "dropdown_label": f"TP +{spec.tp_pct:g}% / SL -{spec.sl_pct:g}% | {signal}",
                "entry_close": entry_close,
                "entry_close_display": format_price(entry_close),
                "tp_price": tp_price,
                "sl_price": sl_price,
                "tp_price_display": format_price(tp_price),
                "sl_price_display": format_price(sl_price),
                "candle_time": snapshot.get("candle_time") if snapshot else None,
                "generated_at": snapshot.get("generated_at") if snapshot else None,
                "base_scores": base_scores,
            }
        )

    scored_indices = [
        index
        for index, result in enumerate(results)
        if result["score"] is not None
    ]
    default_index = (
        max(scored_indices, key=lambda index: results[index]["score"])
        if scored_indices
        else 0
    )
    for index, result in enumerate(results):
        result["is_default"] = index == default_index

    return results


def build_compact_summary(symbol):
    symbol = normalize_symbol(symbol)
    history = fetch_history(symbol, "5d", "1d")
    price = summarize_latest_price(history["candles"])
    return {
        "symbol": symbol,
        "company_name": COMPANY_NAMES.get(symbol, symbol),
        "price": price,
        "data_source": describe_source(history),
        "is_local_symbol": symbol in get_available_symbols(),
    }


def summarize_latest_price(candles):
    if not candles:
        return {
            "last": None,
            "previous": None,
            "change": None,
            "change_pct": None,
            "last_updated": None,
            "volume": None,
            "display": "לא זמין",
            "change_display": "לא זמין",
            "change_class": "",
            "volume_display": "לא זמין",
        }

    last_candle = candles[-1]
    previous_candle = candles[-2] if len(candles) > 1 else None
    last_price = safe_float(last_candle.get("close"))
    previous_price = safe_float(previous_candle.get("close")) if previous_candle else None
    change = None
    change_pct = None
    if last_price is not None and previous_price not in (None, 0):
        change = last_price - previous_price
        change_pct = (change / previous_price) * 100

    return {
        "last": last_price,
        "previous": previous_price,
        "change": change,
        "change_pct": change_pct,
        "last_updated": format_datetime(last_candle.get("date")),
        "volume": safe_float(last_candle.get("volume")),
        "display": format_price(last_price),
        "change_display": format_change(change, change_pct),
        "change_class": "positive" if (change or 0) >= 0 else "negative",
        "volume_display": format_compact_number(last_candle.get("volume")),
    }


def calculate_indicators(candles, local_features):
    frame = candles_to_frame(candles)
    close = frame["close"] if not frame.empty else pd.Series(dtype=float)
    high = frame["high"] if not frame.empty else pd.Series(dtype=float)
    low = frame["low"] if not frame.empty else pd.Series(dtype=float)
    volume = frame["volume"] if "volume" in frame.columns else pd.Series(dtype=float)

    sma_20 = latest_series_value(close.rolling(20).mean())
    sma_50 = latest_series_value(close.rolling(50).mean())
    sma_150 = latest_series_value(close.rolling(150).mean())
    sma_200 = latest_series_value(close.rolling(200).mean())
    ema_20 = latest_series_value(close.ewm(span=20, adjust=False).mean()) if not close.empty else None
    macd = None
    if len(close) >= 26:
        macd_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
        macd = latest_series_value(macd_line)

    calculated_rsi = calculate_rsi(close)
    calculated_cci = calculate_cci(high, low, close)
    calculated_atr_pct = calculate_atr_pct(high, low, close)

    rsi = feature_float(local_features, "rsi", calculated_rsi)
    cci = feature_float(local_features, "cci", calculated_cci)
    atr_pct = calculated_atr_pct if calculated_atr_pct is not None else feature_float(local_features, "atr")
    latest_volume = latest_series_value(volume)

    golden_cross = feature_truthy(local_features.get("golden_cross"))
    double_bottom_status = decode_double_bottom_status(local_features.get("double_bottom"))
    double_bottom = double_bottom_status == "Detected"
    head_shoulders = feature_truthy(local_features.get("reversal_head_and_shoulders"))
    sma_50_over_long = feature_truthy(local_features.get("sma_50_over_sma_150"))

    return {
        "rsi": rsi,
        "macd": macd,
        "sma_20": sma_20,
        "sma_50": sma_50,
        "sma_long": sma_200 or sma_150,
        "sma_long_label": "SMA 200" if sma_200 is not None else "SMA 150",
        "ema_20": ema_20,
        "cci": cci,
        "atr_pct": atr_pct,
        "volume": latest_volume,
        "golden_cross": golden_cross,
        "double_bottom": double_bottom,
        "double_bottom_status": double_bottom_status,
        "head_shoulders": head_shoulders,
        "sma_50_over_long": sma_50_over_long,
    }


def build_indicator_sections(indicators, fibonacci_signal):
    return [
        {
            "title": "Technical",
            "cards": [
                indicator_card(
                    "RSI 14",
                    indicators["rsi"],
                    css_class=class_for_rsi(indicators["rsi"]),
                ),
                indicator_card("MACD", indicators["macd"], css_class="technical-value"),
                indicator_card(
                    "CCI",
                    indicators["cci"],
                    css_class=class_for_cci(indicators["cci"]),
                ),
                indicator_card("ATR %", indicators["atr_pct"], suffix="%", css_class="technical-value"),
                indicator_card(
                    "Volume",
                    indicators["volume"],
                    formatter=format_compact_number,
                    css_class="technical-value",
                ),
            ],
        },
        {
            "title": "Moving averages",
            "cards": [
                indicator_card(
                    "SMA 20",
                    indicators["sma_20"],
                    formatter=format_price,
                    css_class="technical-value",
                ),
                indicator_card(
                    "SMA 50",
                    indicators["sma_50"],
                    formatter=format_price,
                    css_class="technical-value",
                ),
                indicator_card(
                    indicators["sma_long_label"],
                    indicators["sma_long"],
                    formatter=format_price,
                    css_class="technical-value",
                ),
                indicator_card(
                    "EMA 20",
                    indicators["ema_20"],
                    formatter=format_price,
                    css_class="technical-value",
                ),
            ],
        },
        {
            "title": "Strategies",
            "cards": [
                status_indicator_card("Golden Cross", detected_status(indicators["golden_cross"])),
                status_indicator_card("Double Bottom", indicators["double_bottom_status"]),
                status_indicator_card("Head & Shoulders", detected_status(indicators["head_shoulders"])),
                fibonacci_signal,
            ],
        },
    ]


def indicator_card(label, value, suffix="", formatter=None, css_class=None):
    formatter = formatter or format_number
    return {
        "label": label,
        "value": formatter(value) if not suffix else f"{format_number(value)}{suffix}" if value is not None else "לא זמין",
        "class": css_class or indicator_class(value),
    }


def status_indicator_card(label, status):
    return {
        "label": label,
        "value": status,
        "class": "strategy-status",
    }


def build_fibonacci_signal(local_features):
    for key, label, css_class in FIBONACCI_FEATURES:
        if feature_truthy(local_features.get(key)):
            return {
                "label": "Fibonacci",
                "value": label,
                "class": f"strategy-status {css_class}",
            }
    return {
        "label": "Fibonacci",
        "value": "Not Detected",
        "class": "strategy-status fibonacci-not-detected",
    }


def build_candlestick_chart(symbol, candles):
    """Build one interactive stock chart with Israel-local display times.

    Candle timestamps remain UTC in the data pipeline. Only the Plotly x-axis
    and hover labels are converted to ``Asia/Jerusalem``, preserving correct
    daylight-saving offsets without changing market-data persistence.

    :param symbol: Normalized stock symbol used in the chart title.
    :param candles: Sequence of timestamped OHLCV candle mappings.
    :return: Embeddable Plotly HTML, or an empty string without usable data.
    """
    if not candles or go is None or make_subplots is None or to_html is None:
        return ""

    frame = candles_to_frame(candles)
    if frame.empty:
        return ""
    display_dates = frame["date"].dt.tz_convert(
        time_service.ISRAEL_TIMEZONE_NAME
    )
    frame["chart_date"] = display_dates.dt.strftime("%Y-%m-%dT%H:%M:%S%z")
    frame["hover_date"] = display_dates.dt.strftime("%b %d, %Y %H:%M")

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.76, 0.24],
    )

    fig.add_trace(
        go.Candlestick(
            x=frame["chart_date"],
            open=frame["open"],
            high=frame["high"],
            low=frame["low"],
            close=frame["close"],
            name="",
            customdata=frame["hover_date"],
            hovertemplate=(
                "<b>%{customdata}</b><br>"
                "High: %{high:,.2f}<br>"
                "Close: %{close:,.2f}<br>"
                "Open: %{open:,.2f}<br>"
                "Low: %{low:,.2f}"
                "<extra></extra>"
            ),
            increasing_line_color="#21dc8b",
            decreasing_line_color="#ff556f",
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Bar(
            x=frame["chart_date"],
            y=frame["volume"],
            name="",
            marker_color="rgba(75, 141, 255, 0.48)",
            customdata=frame["hover_date"],
            hovertemplate="<b>%{customdata}</b><br>Volume: %{y:,.0f}<extra></extra>",
        ),
        row=2,
        col=1,
    )

    fig.update_layout(
        height=540,
        margin={"l": 56, "r": 24, "t": 26, "b": 64},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(5,12,22,0.34)",
        font={"color": "#d9e1f2", "family": "Segoe UI, Arial, sans-serif"},
        dragmode="zoom",
        hovermode="closest",
        hoverlabel={
            "bgcolor": "rgba(7, 15, 28, 0.96)",
            "bordercolor": "rgba(129, 159, 213, 0.38)",
            "font": {"color": "#ffffff", "size": 13},
            "align": "left",
        },
        showlegend=False,
        xaxis_rangeslider_visible=False,
    )
    fig.update_xaxes(
        automargin=True,
        gridcolor="rgba(129,159,213,0.10)",
        tickangle=0,
        tickfont={"size": 11},
        type="category",
    )
    fig.update_yaxes(gridcolor="rgba(129,159,213,0.10)", fixedrange=True)

    return to_html(
        fig,
        full_html=False,
        include_plotlyjs=True,
        config={"displayModeBar": False, "responsive": True},
        post_script=build_chart_post_script(frame),
    )


def build_chart_post_script(frame):
    """Build responsive Plotly controls with Israel-local tick formatting.

    :param frame: Chart data frame containing offset-bearing Israel labels.
    :return: Browser script that preserves zoom behavior and formats every
        visible calendar/time label explicitly in ``Asia/Jerusalem``.
    """
    labels = frame["chart_date"].tolist()
    highs = [safe_float(value) for value in frame["high"].tolist()]
    lows = [safe_float(value) for value in frame["low"].tolist()]
    volumes = [safe_float(value) or 0 for value in frame["volume"].tolist()]
    dates = frame["chart_date"].tolist()

    return f"""
    (function() {{
      const gd = document.getElementById('{{plot_id}}');
      const labels = {json.dumps(labels)};
      const highs = {json.dumps(highs)};
      const lows = {json.dumps(lows)};
      const volumes = {json.dumps(volumes)};
      const dates = {json.dumps(dates)}.map((value) => new Date(value));
      const dateParts = labels.map((value) => {{
        const match = /^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})/.exec(value);
        return match
          ? {{ year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) }}
          : null;
      }});
      const israelTimeZone = 'Asia/Jerusalem';
      const monthFormatter = new Intl.DateTimeFormat('en-US', {{ month: 'short', timeZone: israelTimeZone }});
      const dayFormatter = new Intl.DateTimeFormat('en-US', {{ day: 'numeric', timeZone: israelTimeZone }});
      const timeFormatter = new Intl.DateTimeFormat('en-US', {{ month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: israelTimeZone }});

      function clamp(index) {{
        return Math.max(0, Math.min(labels.length - 1, index));
      }}

      function valueToIndex(value, fallback) {{
        if (value === undefined || value === null) {{
          return fallback;
        }}
        if (typeof value === 'number' && Number.isFinite(value)) {{
          return clamp(Math.round(value));
        }}
        const exactIndex = labels.indexOf(String(value));
        if (exactIndex >= 0) {{
          return exactIndex;
        }}
        const numericValue = Number(value);
        if (Number.isFinite(numericValue)) {{
          return clamp(Math.round(numericValue));
        }}
        const parsedDate = new Date(value);
        if (!Number.isNaN(parsedDate.getTime())) {{
          let bestIndex = fallback;
          let bestDistance = Infinity;
          dates.forEach((date, index) => {{
            const distance = Math.abs(date.getTime() - parsedDate.getTime());
            if (distance < bestDistance) {{
              bestDistance = distance;
              bestIndex = index;
            }}
          }});
          return clamp(bestIndex);
        }}
        return fallback;
      }}

      function visibleRange(rangeStart, rangeEnd) {{
        let start = valueToIndex(rangeStart, 0);
        let end = valueToIndex(rangeEnd, labels.length - 1);
        if (start > end) {{
          const temp = start;
          start = end;
          end = temp;
        }}
        return {{ start: clamp(start), end: clamp(end) }};
      }}

      function spanDays(start, end) {{
        const firstDate = dates[start];
        const lastDate = dates[end];
        if (!firstDate || !lastDate) {{
          return 0;
        }}
        return Math.abs(lastDate.getTime() - firstDate.getTime()) / 86400000;
      }}

      function maxTickCount(chartWidth, daysVisible) {{
        if (daysVisible > 90) {{
          return Math.max(3, Math.floor(chartWidth / 165));
        }}
        if (daysVisible > 5) {{
          return Math.max(8, Math.floor(chartWidth / 46));
        }}
        return Math.max(5, Math.floor(chartWidth / 72));
      }}

      function isNewMonth(index, previousIndex) {{
        const current = dateParts[index];
        const previous = dateParts[previousIndex];
        return !current || !previous || previous.month !== current.month || previous.year !== current.year;
      }}

      function formatTick(index, daysVisible, previousIndex) {{
        const date = dates[index];
        if (!date || Number.isNaN(date.getTime())) {{
          return labels[index];
        }}
        if (daysVisible > 90) {{
          const currentParts = dateParts[index];
          const previousParts = dateParts[previousIndex];
          if (!currentParts) {{
            return labels[index];
          }}
          if (!previousParts || previousParts.year !== currentParts.year) {{
            return String(currentParts.year);
          }}
          return monthFormatter.format(date);
        }}
        if (daysVisible > 5) {{
          if (isNewMonth(index, previousIndex)) {{
            return monthFormatter.format(date);
          }}
          return dayFormatter.format(date);
        }}
        return timeFormatter.format(date);
      }}

      function buildTicks(start, end) {{
        const total = Math.max(1, end - start + 1);
        const chartWidth = Math.max(360, gd.clientWidth || 900);
        const daysVisible = spanDays(start, end);
        const maxTicks = maxTickCount(chartWidth, daysVisible);
        const tickIndexes = [];

        if (daysVisible > 90) {{
          for (let index = start; index <= end; index += 1) {{
            const current = dateParts[index];
            const previous = dateParts[index - 1];
            if (!current || !previous || current.month !== previous.month || current.year !== previous.year) {{
              tickIndexes.push(index);
            }}
          }}
        }} else {{
          const step = Math.max(1, Math.ceil(total / maxTicks));
          for (let index = start; index <= end; index += step) {{
            tickIndexes.push(index);
          }}
        }}

        const stride = Math.max(1, Math.ceil(tickIndexes.length / maxTicks));
        const reducedIndexes = tickIndexes.filter((_, index) => index % stride === 0);
        if (!reducedIndexes.includes(end) && reducedIndexes.length < maxTicks) {{
          reducedIndexes.push(end);
        }}

        return {{
          vals: reducedIndexes.map((index) => labels[index]),
          text: reducedIndexes.map((index, offset) => formatTick(index, daysVisible, reducedIndexes[offset - 1])),
        }};
      }}

      function updateVisibleAxes(rangeStart, rangeEnd) {{
        if (!labels.length) {{
          return;
        }}
        const bounds = visibleRange(rangeStart, rangeEnd);
        const visibleHighs = highs.slice(bounds.start, bounds.end + 1).filter(Number.isFinite);
        const visibleLows = lows.slice(bounds.start, bounds.end + 1).filter(Number.isFinite);
        const visibleVolumes = volumes.slice(bounds.start, bounds.end + 1).filter(Number.isFinite);
        if (!visibleHighs.length || !visibleLows.length) {{
          return;
        }}

        const maxHigh = Math.max(...visibleHighs);
        const minLow = Math.min(...visibleLows);
        const pricePadding = Math.max((maxHigh - minLow) * 0.08, Math.abs(maxHigh || minLow || 1) * 0.01, 0.5);
        const maxVolume = Math.max(...visibleVolumes, 1);
        const ticks = buildTicks(bounds.start, bounds.end);

        Plotly.relayout(gd, {{
          'yaxis.range': [minLow - pricePadding, maxHigh + pricePadding],
          'yaxis.autorange': false,
          'yaxis2.range': [0, maxVolume * 1.15],
          'yaxis2.autorange': false,
          'xaxis.tickmode': 'array',
          'xaxis.tickvals': ticks.vals,
          'xaxis.ticktext': ticks.text,
          'xaxis.tickangle': 0,
          'xaxis.automargin': true,
          'xaxis2.tickmode': 'array',
          'xaxis2.tickvals': ticks.vals,
          'xaxis2.ticktext': ticks.text,
          'xaxis2.tickangle': 0,
          'xaxis2.automargin': true,
        }});
      }}

      gd.on('plotly_relayout', function(eventData) {{
        const hasXRange = Object.prototype.hasOwnProperty.call(eventData, 'xaxis.range[0]') ||
          Object.prototype.hasOwnProperty.call(eventData, 'xaxis.range') ||
          Object.prototype.hasOwnProperty.call(eventData, 'xaxis2.range[0]') ||
          Object.prototype.hasOwnProperty.call(eventData, 'xaxis2.range') ||
          eventData['xaxis2.autorange'] ||
          eventData['xaxis.autorange'];
        if (!hasXRange) {{
          return;
        }}

        if (eventData['xaxis.autorange'] || eventData['xaxis2.autorange']) {{
          updateVisibleAxes(labels[0], labels[labels.length - 1]);
          return;
        }}

        const range = eventData['xaxis.range'] || eventData['xaxis2.range'] || [];
        const rangeStart = eventData['xaxis.range[0]'] ?? eventData['xaxis2.range[0]'] ?? range[0] ?? labels[0];
        const rangeEnd = eventData['xaxis.range[1]'] ?? eventData['xaxis2.range[1]'] ?? range[1] ?? labels[labels.length - 1];
        updateVisibleAxes(rangeStart, rangeEnd);
      }});

      window.addEventListener('resize', function() {{
        const axisRange = gd.layout && ((gd.layout.xaxis2 && gd.layout.xaxis2.range) || (gd.layout.xaxis && gd.layout.xaxis.range));
        updateVisibleAxes(axisRange && axisRange[0] ? axisRange[0] : labels[0], axisRange && axisRange[1] ? axisRange[1] : labels[labels.length - 1]);
      }});

      setTimeout(function() {{
        updateVisibleAxes(labels[0], labels[labels.length - 1]);
      }}, 0);
    }})();
    """


def history_payload(symbol, period, interval):
    symbol = normalize_symbol(symbol)
    period = normalize_range(period)
    interval = normalize_interval(interval)
    history = fetch_history(symbol, period, interval)
    return {
        "symbol": symbol,
        "range": period,
        "interval": interval,
        "candles": history["candles"],
    }


def describe_source(history):
    source = history.get("source")
    if source == "local":
        return "stockdata"
    if source == "yfinance_cache":
        return "Yahoo Finance cache"
    if source == "yfinance":
        return "Yahoo Finance"
    return "לא זמין"


def calculate_rsi(close, window=14):
    if len(close) <= window:
        return None

    delta = close.diff()
    gain = delta.clip(lower=0).rolling(window).mean()
    loss = (-delta.clip(upper=0)).rolling(window).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return latest_series_value(rsi)


def calculate_cci(high, low, close, window=20):
    if len(close) < window:
        return None

    typical_price = (high + low + close) / 3
    sma = typical_price.rolling(window).mean()
    mean_deviation = typical_price.rolling(window).apply(
        lambda values: np.mean(np.abs(values - values.mean())),
        raw=False,
    )
    cci = (typical_price - sma) / (0.015 * mean_deviation.replace(0, np.nan))
    return latest_series_value(cci)


def calculate_atr_pct(high, low, close, window=14):
    if len(close) <= window:
        return None

    previous_close = close.shift(1)
    ranges = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    )
    true_range = ranges.max(axis=1)
    atr = true_range.rolling(window).mean()
    latest_atr = latest_series_value(atr)
    latest_close = latest_series_value(close)
    if latest_atr is None or latest_close in (None, 0):
        return None
    return (latest_atr / latest_close) * 100


def latest_series_value(series):
    if series is None or series.empty:
        return None

    value = series.dropna().iloc[-1] if not series.dropna().empty else None
    return safe_float(value)


def feature_float(features, key, fallback=None):
    value = safe_float(features.get(key))
    return fallback if value is None else value


def feature_truthy(value):
    if value is None:
        return False

    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value) > 0

    if isinstance(value, str):
        stripped = value.strip().lower()
        if stripped in ("true", "yes", "1"):
            return True
        if stripped in ("false", "no", "0", ""):
            return False
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return "1" in stripped
            return any(feature_truthy(item) for item in parsed)

    return bool(value)


def decode_double_bottom_status(value):
    parsed = parse_one_hot_value(value)
    if parsed:
        for index, is_active in enumerate(parsed[: len(DOUBLE_BOTTOM_STATES)]):
            if feature_truthy(is_active):
                return DOUBLE_BOTTOM_STATES[index]
    return "Detected" if feature_truthy(value) else "Not Detected"


def detected_status(value):
    return "Detected" if feature_truthy(value) else "Not Detected"


def parse_one_hot_value(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                return []
            return parsed if isinstance(parsed, list) else []
    return []


def safe_float(value):
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric):
        return None
    return numeric


def format_price(value):
    value = safe_float(value)
    if value is None:
        return "לא זמין"
    return f"${value:,.2f}"


def format_number(value):
    value = safe_float(value)
    if value is None:
        return "לא זמין"
    return f"{value:,.2f}"


def format_change(change, change_pct):
    if change is None or change_pct is None:
        return "לא זמין"
    sign = "+" if change >= 0 else ""
    return f"{sign}{change:,.2f} ({sign}{change_pct:.2f}%)"


def format_signed_percent(value):
    value = safe_float(value)
    if value is None:
        return "לא זמין"
    sign = "+" if value >= 0 else ""
    return f"{sign}{value:.2f}%"


def format_compact_number(value):
    value = safe_float(value)
    if value is None:
        return "לא זמין"
    abs_value = abs(value)
    if abs_value >= 1_000_000_000:
        return f"{value / 1_000_000_000:.2f}B"
    if abs_value >= 1_000_000:
        return f"{value / 1_000_000:.2f}M"
    if abs_value >= 1_000:
        return f"{value / 1_000:.2f}K"
    return f"{value:,.0f}"


def format_datetime(value: object) -> str | None:
    """Format one market timestamp for Israel-local presentation.

    A midnight candle represents a whole trading date and therefore keeps its
    date-only display. Intraday timestamps are converted with the IANA Israel
    timezone so both winter UTC+2 and summer UTC+3 are handled correctly.

    :param value: Scalar date/time accepted by ``pandas.to_datetime``.
    :return: Date-only or Israel-local date/time text, ``None`` for an empty
        value, or the original text when parsing is impossible.
    """
    if not value:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return str(value)
    if parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0:
        return parsed.strftime("%Y-%m-%d")
    return time_service.format_israel_datetime(
        parsed.to_pydatetime(),
        "%Y-%m-%d %H:%M",
    )


def indicator_class(value):
    numeric = safe_float(value)
    if numeric is None:
        return "muted"
    return "negative" if numeric < 0 else "positive"


def class_for_rsi(value):
    value = safe_float(value)
    if value is None:
        return "muted"
    if value > 70:
        return "negative"
    if value < 30:
        return "positive"
    return "technical-value"


def class_for_cci(value):
    value = safe_float(value)
    if value is None:
        return "muted"
    if value < -100:
        return "positive"
    if value > 100:
        return "negative"
    return "technical-value"
