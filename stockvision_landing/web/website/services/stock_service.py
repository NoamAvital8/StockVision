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

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - handled gracefully at runtime
    yf = None

try:
    import plotly.graph_objects as go
    from plotly.offline import plot
    from plotly.subplots import make_subplots
except ImportError:  # pragma: no cover - handled gracefully at runtime
    go = None
    plot = None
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

DOUBLE_BOTTOM_STATES = ["Detected", "Waiting for breakout", "Not detected"]

FIBONACCI_FEATURES = [
    ("In Golden Zone", "in golden zone"),
    ("Golden Zone Breakout", "golden zone breakout"),
    ("Golden Breakout Zone", "golden breakout zone"),
    ("Soft Zone", "soft zone"),
    ("Soft Zone Breakout", "soft zone breakout"),
    ("Soft Breakout Zone", "soft breakout zone"),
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
    stockdata_dir = get_stockdata_dir()
    if not stockdata_dir.exists():
        return []

    return sorted({path.stem.upper() for path in stockdata_dir.glob("*.csv")})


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
        "indicators": indicators,
        "indicator_cards": build_indicator_cards(indicators),
        "fibonacci_signal": fibonacci_signal,
        "feature_summary": build_feature_summary(local_features),
        "technical_summary": build_technical_summary(indicators, price_summary),
        "data_source": describe_source(chart_history),
        "data_notice": data_notice,
        "error_message": error_message,
    }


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


def build_indicator_cards(indicators):
    return [
        indicator_card(
            "RSI 14",
            indicators["rsi"],
            note_for_rsi(indicators["rsi"]),
            css_class=class_for_rsi(indicators["rsi"]),
        ),
        indicator_card("MACD", indicators["macd"], css_class="technical-value"),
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
        indicator_card(
            "CCI",
            indicators["cci"],
            note_for_cci(indicators["cci"]),
            css_class=class_for_cci(indicators["cci"]),
        ),
        indicator_card("ATR %", indicators["atr_pct"], suffix="%", css_class="technical-value"),
        indicator_card(
            "Volume",
            indicators["volume"],
            formatter=format_compact_number,
            css_class="technical-value",
        ),
        status_indicator_card("Golden Cross", detected_status(indicators["golden_cross"])),
        status_indicator_card("Double Bottom", indicators["double_bottom_status"]),
        status_indicator_card("Head & Shoulders", detected_status(indicators["head_shoulders"])),
    ]


def indicator_card(label, value, note=None, suffix="", formatter=None, css_class=None):
    formatter = formatter or format_number
    return {
        "label": label,
        "value": formatter(value) if not suffix else f"{format_number(value)}{suffix}" if value is not None else "לא זמין",
        "note": note or ("מחושב מנתוני מחיר" if value is not None else "לא זמין"),
        "class": css_class or indicator_class(value),
    }


def status_indicator_card(label, status):
    return {
        "label": label,
        "value": status,
        "note": "local CSV strategy feature",
        "class": "strategy-status",
    }


def build_feature_summary(local_features):
    if not local_features:
        return []

    feature_keys = [
        ("gap", "Gap"),
        ("performance_5", "Performance 5"),
        ("performance_25", "Performance 25"),
        ("sma_50_over_sma_150", "SMA50 מעל SMA150"),
        ("golden_cross", "Golden Cross"),
        ("double_bottom", "Double Bottom"),
        ("reversal_head_and_shoulders", "Head & Shoulders"),
    ]

    summary = []
    for key, label in feature_keys:
        value = local_features.get(key)
        if value is not None:
            summary.append(
                {
                    "label": label,
                    "value": format_feature_value(key, value),
                    "class": feature_value_class(key),
                }
            )
    return summary


def build_fibonacci_signal(local_features):
    for key, label in FIBONACCI_FEATURES:
        if feature_truthy(local_features.get(key)):
            return {"label": "Fibonacci", "value": label, "class": "strategy-status"}
    return {"label": "Fibonacci", "value": "not detected", "class": "strategy-status"}


def feature_value_class(key):
    if key in ("golden_cross", "double_bottom", "reversal_head_and_shoulders"):
        return "strategy-status"
    return "technical-value"


def build_technical_summary(indicators, price_summary):
    messages = []
    tone = "neutral"
    rsi = indicators.get("rsi")
    last_price = price_summary.get("last")
    sma_50 = indicators.get("sma_50")
    sma_long = indicators.get("sma_long")

    if rsi is not None:
        if rsi > 70:
            messages.append("RSI גבוה מ-70: זהירות מאפשרות למצב קניית יתר.")
            tone = "warning"
        elif rsi < 30:
            messages.append("RSI נמוך מ-30: קיימת אפשרות להתאוששות טכנית.")
            tone = "positive"

    if last_price is not None and sma_50 is not None:
        if last_price > sma_50 and (sma_long is None or sma_50 > sma_long):
            messages.append("המחיר מעל SMA50 והמגמה נראית חיובית בטווח הנבדק.")
            tone = "positive" if tone != "warning" else tone
        elif last_price < sma_50:
            messages.append("המחיר מתחת ל-SMA50: המגמה הטכנית חלשה יותר.")
            tone = "warning"

    if indicators.get("golden_cross"):
        messages.append("Golden Cross מופיע במאפיינים המקומיים כסימן חיובי.")
        tone = "positive" if tone != "warning" else tone

    if indicators.get("head_shoulders"):
        messages.append("תבנית Head & Shoulders מופיעה במאפיינים המקומיים ודורשת זהירות.")
        tone = "warning"

    if not messages:
        messages.append("אין מספיק נתונים ליצירת אינדיקציה טכנית ברורה.")

    return {
        "title": "סיכום טכני ראשוני",
        "tone": tone,
        "messages": messages,
        "disclaimer": "אינדיקציה טכנית בלבד, לא המלצת השקעה.",
    }


def build_candlestick_chart(symbol, candles):
    if not candles or go is None or make_subplots is None or plot is None:
        return ""

    frame = candles_to_frame(candles)
    if frame.empty:
        return ""
    frame["chart_date"] = frame["date"].dt.strftime("%Y-%m-%d %H:%M")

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
            name=symbol,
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
            name="Volume",
            marker_color="rgba(75, 141, 255, 0.48)",
        ),
        row=2,
        col=1,
    )

    fig.update_layout(
        height=540,
        margin={"l": 24, "r": 24, "t": 26, "b": 24},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(5,12,22,0.34)",
        font={"color": "#d9e1f2", "family": "Segoe UI, Arial, sans-serif"},
        showlegend=False,
        xaxis_rangeslider_visible=False,
    )
    fig.update_xaxes(gridcolor="rgba(129,159,213,0.10)", type="category")
    fig.update_yaxes(gridcolor="rgba(129,159,213,0.10)")

    return plot(
        fig,
        output_type="div",
        include_plotlyjs=True,
        config={"displayModeBar": False, "responsive": True},
    )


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
    return "Detected" if feature_truthy(value) else "Not detected"


def detected_status(value):
    return "Detected" if feature_truthy(value) else "Not detected"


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


def format_datetime(value):
    if not value:
        return None
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return str(value)
    return parsed.strftime("%Y-%m-%d %H:%M")


def format_feature_value(key, value):
    if key == "double_bottom":
        return decode_double_bottom_status(value)
    if key in ("golden_cross", "reversal_head_and_shoulders", "sma_50_over_sma_150"):
        return detected_status(value)

    numeric = safe_float(value)
    if numeric is not None:
        return format_number(numeric)
    return str(value)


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
    return "positive"


def class_for_cci(value):
    value = safe_float(value)
    if value is None:
        return "muted"
    return "positive" if value >= 0 else "negative"


def note_for_rsi(value):
    value = safe_float(value)
    if value is None:
        return None
    if value > 70:
        return "קניית יתר"
    if value < 30:
        return "מכירת יתר"
    return "ניטרלי"


def note_for_cci(value):
    value = safe_float(value)
    if value is None:
        return None
    if value > 100:
        return "חוזק חיובי"
    if value < -100:
        return "חולשה"
    return "ניטרלי"
