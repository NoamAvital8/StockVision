from __future__ import annotations

import argparse
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from tqdm import tqdm

from build_hourly_data import (
    DEFAULT_PAIRS,
    DEFAULT_SYMBOLS,
    MARKET_TICKERS,
    build_feature_row,
    clean_feature_frame,
    write_labeled_outputs,
)
from enrich_sector_features import (
    SECTOR_TO_ETF,
    load_symbol_sector_map,
    normalize_sector,
    sanitize_column_name,
)
from label_historical_data import parse_tp_sl_pair, pair_folder_name, validate_tp_sl_pairs


MASSIVE_BASE_URL = "https://api.massive.com"
DEFAULT_INTERVAL = "15m"
DEFAULT_YEARS = 1.0
DEFAULT_MIN_HISTORY_ROWS = 600
DEFAULT_REQUEST_PAUSE_SECONDS = 0.0
DEFAULT_RATE_LIMIT_SLEEP_SECONDS = 60.0
DEFAULT_SYMBOLS_FILE = "stocks.txt"
DEFAULT_SYMBOL_WORKERS = 1
SHARED_CHANGES_CACHE_NAME = "intraday_shared_changes.parquet"
SHARED_CHANGES_CACHE_META_NAME = "intraday_shared_changes_metadata.json"
VOLUME_BARS = 20
VOLUME_PERIODS = [20, 50, 150]
CRYPTO_TICKERS = {
    "bitcoin": "X:BTCUSD",
    "ethereum": "X:ETHUSD",
}
STOCK_MARKET_TICKERS = {
    name: ticker
    for name, ticker in MARKET_TICKERS.items()
    if ticker not in {"BTC-USD", "ETH-USD"}
}
_SYMBOL_WORKER_CONTEXT = {}


def parse_interval(interval: str) -> tuple[int, str]:
    normalized = interval.strip().lower()
    aliases = {
        "1h": "60m",
        "1hr": "60m",
        "1hour": "60m",
        "60min": "60m",
        "30min": "30m",
        "15min": "15m",
        "5min": "5m",
        "1min": "1m",
    }
    normalized = aliases.get(normalized, normalized)

    if normalized.endswith("m"):
        multiplier = int(normalized[:-1])
        if multiplier <= 0:
            raise ValueError("minute interval multiplier must be positive")
        return multiplier, "minute"

    if normalized.endswith("d"):
        multiplier = int(normalized[:-1])
        if multiplier <= 0:
            raise ValueError("day interval multiplier must be positive")
        return multiplier, "day"

    raise ValueError(f"unsupported interval: {interval}. Use values like 5m, 15m, 30m, 60m")


def clean_api_key(value: str | None) -> str:
    if value is None:
        return ""

    return value.strip().strip("\"'")


def get_api_key(api_key: str | None = None, env_name: str = "MASSIVE_API_KEY") -> str:
    key = clean_api_key(api_key or os.environ.get(env_name))
    if not key:
        raise RuntimeError(
            f"Missing Massive API key. Set ${env_name} in PowerShell before running this script."
        )
    return key


def default_start_end(years: float) -> tuple[str, str]:
    end = date.today()
    start = end - timedelta(days=math.ceil(years * 365.25))
    return start.isoformat(), end.isoformat()


def append_api_key(url: str, api_key: str) -> str:
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if not any(key == "apiKey" for key, _ in query):
        query.append(("apiKey", api_key))
    return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None

    try:
        return max(float(value), 0.0)
    except ValueError:
        return None


class MassiveRequestCounter:
    def __init__(self, enabled: bool = False) -> None:
        self.enabled = enabled
        self.total = 0
        self.started_at = time.monotonic()
        self.last_request_at: float | None = None

    def next(self, context: str, attempt: int) -> int:
        now = time.monotonic()
        self.total += 1

        if self.enabled:
            elapsed = now - self.started_at
            gap_text = ""
            if self.last_request_at is not None:
                gap_text = f", gap={now - self.last_request_at:.1f}s"
            attempt_text = f", attempt={attempt}" if attempt > 1 else ""
            print(f"Massive request {self.total}: {context}{attempt_text}, elapsed={elapsed:.1f}s{gap_text}")

        self.last_request_at = now
        return self.total


def request_json(
    url: str,
    retries: int = 8,
    pause_seconds: float = 1.0,
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    request_context: str = "unknown",
    request_counter: MassiveRequestCounter | None = None,
) -> dict:
    last_error: Exception | None = None
    for attempt in range(retries):
        request_number = (
            request_counter.next(request_context, attempt + 1)
            if request_counter is not None
            else None
        )
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "stock-data-builder/1.0"})
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
                if request_pause_seconds > 0:
                    time.sleep(request_pause_seconds)
                return payload
        except urllib.error.HTTPError as exc:
            last_error = exc
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code == 429 and attempt < retries - 1:
                wait_seconds = parse_retry_after(exc.headers.get("Retry-After")) or rate_limit_sleep_seconds
                request_text = (
                    f" on request {request_number} ({request_context})"
                    if request_number is not None
                    else ""
                )
                print(
                    f"Massive rate limit hit{request_text}; sleeping {wait_seconds:.0f}s "
                    f"before retry {attempt + 2}/{retries}"
                )
                time.sleep(wait_seconds)
                continue

            if exc.code in {500, 502, 503, 504} and attempt < retries - 1:
                time.sleep(pause_seconds * (2 ** attempt))
                continue

            raise RuntimeError(f"Massive HTTP {exc.code}: {body[:300]}") from exc
        except urllib.error.URLError as exc:
            last_error = exc
            if attempt == retries - 1:
                raise RuntimeError(f"Massive request failed: {exc.reason}") from exc

        time.sleep(pause_seconds * (2 ** attempt))

    raise RuntimeError(f"Massive request failed: {last_error}")


def massive_aggregate_url(
    ticker: str,
    multiplier: int,
    timespan: str,
    start: str,
    end: str,
    api_key: str,
) -> str:
    path_ticker = urllib.parse.quote(ticker, safe="")
    query = urllib.parse.urlencode({
        "adjusted": "true",
        "sort": "asc",
        "limit": "50000",
        "apiKey": api_key,
    })
    return (
        f"{MASSIVE_BASE_URL}/v2/aggs/ticker/{path_ticker}"
        f"/range/{multiplier}/{timespan}/{start}/{end}?{query}"
    )


def download_massive_aggregates(
    ticker: str,
    start: str,
    end: str,
    interval: str,
    api_key: str,
    regular_hours_only: bool = True,
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    request_counter: MassiveRequestCounter | None = None,
) -> pd.DataFrame | None:
    multiplier, timespan = parse_interval(interval)
    url = massive_aggregate_url(ticker, multiplier, timespan, start, end, api_key)
    rows: list[dict] = []
    page = 1

    while url:
        payload = request_json(
            url,
            request_pause_seconds=request_pause_seconds,
            rate_limit_sleep_seconds=rate_limit_sleep_seconds,
            request_context=f"{ticker} page {page}",
            request_counter=request_counter,
        )
        status = str(payload.get("status", "")).upper()
        if status not in {"OK", "DELAYED"}:
            message = payload.get("message") or payload.get("error") or payload
            raise RuntimeError(f"Massive returned status={status} for {ticker}: {message}")

        rows.extend(payload.get("results") or [])
        next_url = payload.get("next_url")
        url = append_api_key(next_url, api_key) if next_url else ""
        page += 1

    if not rows:
        return None

    data = pd.DataFrame(rows)
    required = {"o", "h", "l", "c", "t"}
    if not required.issubset(data.columns):
        return None

    timestamp_utc = pd.to_datetime(data["t"], unit="ms", utc=True, errors="coerce")
    data = data.loc[~pd.isna(timestamp_utc)].copy()
    timestamp_utc = timestamp_utc.loc[data.index]

    if regular_hours_only:
        timestamp_ny = timestamp_utc.dt.tz_convert("America/New_York")
        market_open = pd.to_datetime("09:30").time()
        market_close = pd.to_datetime("16:00").time()
        regular_mask = (
            (timestamp_ny.dt.weekday < 5)
            & (timestamp_ny.dt.time >= market_open)
            & (timestamp_ny.dt.time < market_close)
        )
        data = data.loc[regular_mask].copy()
        timestamp_utc = timestamp_utc.loc[data.index]

    frame = pd.DataFrame({
        "Open": pd.to_numeric(data["o"], errors="coerce"),
        "High": pd.to_numeric(data["h"], errors="coerce"),
        "Low": pd.to_numeric(data["l"], errors="coerce"),
        "Close": pd.to_numeric(data["c"], errors="coerce"),
    })
    if "v" in data.columns:
        frame["Volume"] = pd.to_numeric(data["v"], errors="coerce")

    frame.index = pd.DatetimeIndex(timestamp_utc).tz_convert(None)
    frame = frame.dropna(subset=["Open", "High", "Low", "Close"])
    frame = frame.groupby(level=0).last().sort_index()

    if frame.empty:
        return None

    return frame


def prepare_ohlcv_data(data: pd.DataFrame | None) -> pd.DataFrame | None:
    if data is None or data.empty:
        return None

    required_cols = ["Open", "High", "Low", "Close"]
    if not set(required_cols).issubset(data.columns):
        return None

    columns = required_cols + (["Volume"] if "Volume" in data.columns else [])
    prepared = data[columns].copy()
    prepared.index = pd.to_datetime(prepared.index, utc=True, errors="coerce").tz_convert(None)
    prepared = prepared.groupby(level=0).last().sort_index()

    for column in columns:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")

    prepared = prepared.dropna(subset=required_cols)
    if prepared.empty:
        return None

    if "Volume" in prepared.columns:
        prepared["Volume"] = prepared["Volume"].fillna(0)

    return prepared


def pct_distance(current_value, reference_value) -> float:
    if reference_value is None or pd.isna(reference_value) or reference_value == 0:
        return math.nan
    return 100 * (current_value / reference_value - 1)


def calculate_volume_features(data: pd.DataFrame, bars: int = VOLUME_BARS) -> dict:
    result = {}
    if data is None or "Volume" not in data.columns or len(data) < 2:
        return result

    volume = pd.to_numeric(data["Volume"], errors="coerce")
    current_volume = volume.iloc[-1]

    for period in VOLUME_PERIODS:
        key = f"volume_vs_sma_{period}_pct"
        change_key = f"volume_sma_{period}_change"
        if len(volume) < period + 1:
            result[key] = math.nan
            result[change_key] = math.nan
            continue

        volume_sma = volume.rolling(period).mean()
        result[key] = pct_distance(current_volume, volume_sma.iloc[-1])
        result[change_key] = pct_distance(volume_sma.iloc[-1], volume_sma.iloc[-2])

    max_bars = min(bars, len(volume) - 1)
    for bar in range(max_bars):
        current_index = len(volume) - 1 - bar
        previous_index = current_index - 1
        result[f"volume_{bar}_bars_ago_pct"] = pct_distance(
            volume.iloc[current_index],
            volume.iloc[previous_index],
        )

    for bar in range(max_bars, bars):
        result[f"volume_{bar}_bars_ago_pct"] = math.nan

    return result


def download_many_massive_aggregates(
    tickers: dict[str, str],
    start: str,
    end: str,
    interval: str,
    api_key: str,
    regular_hours_only: bool,
    desc: str,
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    request_counter: MassiveRequestCounter | None = None,
) -> dict[str, pd.DataFrame]:
    downloaded = {}
    for name, ticker in tqdm(tickers.items(), desc=desc, unit="ticker", smoothing=0):
        try:
            data = download_massive_aggregates(
                ticker=ticker,
                start=start,
                end=end,
                interval=interval,
                api_key=api_key,
                regular_hours_only=regular_hours_only,
                request_pause_seconds=request_pause_seconds,
                rate_limit_sleep_seconds=rate_limit_sleep_seconds,
                request_counter=request_counter,
            )
        except Exception as exc:
            print(f"Skipping {ticker}: {type(exc).__name__}: {exc}")
            data = None

        if data is not None and not data.empty:
            downloaded[name] = data

    return downloaded


def pct_change_frame(downloaded: dict[str, pd.DataFrame], rename_prefix: str) -> pd.DataFrame:
    changes = {}
    all_index = None

    for name, data in downloaded.items():
        close = data["Close"].sort_index()
        column = f"{rename_prefix}_{name}_pct_change"
        changes[column] = close.pct_change(fill_method=None) * 100
        all_index = close.index if all_index is None else all_index.union(close.index)

    if all_index is None:
        return pd.DataFrame()

    frame = pd.DataFrame(changes).reindex(all_index).sort_index().ffill().fillna(0)
    return frame


def download_intraday_pct_changes(
    start: str,
    end: str,
    interval: str,
    api_key: str,
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    request_counter: MassiveRequestCounter | None = None,
) -> pd.DataFrame:
    stock_tickers = {
        **STOCK_MARKET_TICKERS,
        **{ticker.lower(): ticker for ticker in sorted(set(SECTOR_TO_ETF.values()))},
    }
    crypto_tickers = CRYPTO_TICKERS

    stock_data = download_many_massive_aggregates(
        stock_tickers,
        start=start,
        end=end,
        interval=interval,
        api_key=api_key,
        regular_hours_only=True,
        desc="market/sector",
        request_pause_seconds=request_pause_seconds,
        rate_limit_sleep_seconds=rate_limit_sleep_seconds,
        request_counter=request_counter,
    )
    crypto_data = download_many_massive_aggregates(
        crypto_tickers,
        start=start,
        end=end,
        interval=interval,
        api_key=api_key,
        regular_hours_only=False,
        desc="crypto",
        request_pause_seconds=request_pause_seconds,
        rate_limit_sleep_seconds=rate_limit_sleep_seconds,
        request_counter=request_counter,
    )

    stock_changes = pct_change_frame(stock_data, "market")
    rename_map = {
        column: column.replace("market_xl", "sector_etf_xl")
        for column in stock_changes.columns
        if column.startswith("market_xl")
    }
    stock_changes = stock_changes.rename(columns=rename_map)
    crypto_changes = pct_change_frame(crypto_data, "market")

    if stock_changes.empty and crypto_changes.empty:
        raise RuntimeError("no Massive market/sector/crypto change data downloaded")

    all_index = stock_changes.index.union(crypto_changes.index)
    return pd.concat(
        [
            stock_changes.reindex(all_index),
            crypto_changes.reindex(all_index),
        ],
        axis=1,
    ).sort_index().ffill().fillna(0)


def shared_changes_cache_paths(output_root: Path) -> tuple[Path, Path]:
    return output_root / SHARED_CHANGES_CACHE_NAME, output_root / SHARED_CHANGES_CACHE_META_NAME


def load_shared_changes_cache(
    output_root: Path,
    start: str,
    end: str,
    interval: str,
    allow_date_mismatch: bool = False,
) -> pd.DataFrame | None:
    cache_path, metadata_path = shared_changes_cache_paths(output_root)
    if not cache_path.exists() or not metadata_path.exists():
        return None

    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    expected = {
        "source": "massive",
        "interval": interval,
    }
    if any(metadata.get(key) != value for key, value in expected.items()):
        return None
    if not allow_date_mismatch and (metadata.get("start") != start or metadata.get("end") != end):
        return None

    try:
        cached = pd.read_parquet(cache_path)
    except Exception as exc:
        print(f"Ignoring shared changes cache: {type(exc).__name__}: {exc}")
        return None

    date_column = None
    for candidate in ("date", "t", "timestamp"):
        if candidate in cached.columns:
            date_column = candidate
            break

    if date_column is None and len(cached.columns) > 0:
        first_column = cached.columns[0]
        parsed_dates = pd.to_datetime(cached[first_column], errors="coerce")
        if parsed_dates.notna().any():
            date_column = first_column

    if date_column is None:
        return None

    cached["date"] = pd.to_datetime(cached[date_column], errors="coerce")
    if date_column != "date":
        cached = cached.drop(columns=[date_column])
    cached = cached.dropna(subset=["date"]).set_index("date").sort_index()
    if cached.empty:
        return None

    return cached


def save_shared_changes_cache(
    output_root: Path,
    changes: pd.DataFrame,
    start: str,
    end: str,
    interval: str,
) -> None:
    cache_path, metadata_path = shared_changes_cache_paths(output_root)
    output_root.mkdir(parents=True, exist_ok=True)

    cache_frame = changes.reset_index()
    first_column = cache_frame.columns[0]
    cache_frame = cache_frame.rename(columns={first_column: "date"})
    cache_frame.to_parquet(cache_path, index=False)

    metadata = {
        "source": "massive",
        "start": start,
        "end": end,
        "interval": interval,
        "rows": len(changes),
        "columns": list(changes.columns),
        "saved_at": pd.Timestamp.utcnow().isoformat(),
    }
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")


def load_symbols_file(path: str | Path) -> list[str]:
    symbols_path = Path(path)
    symbols = []
    for line in symbols_path.read_text(encoding="utf-8").splitlines():
        symbol = line.strip().upper()
        if symbol and not symbol.startswith("#"):
            symbols.append(symbol)
    return symbols


def count_csv_rows(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8") as file:
            return max(sum(1 for _ in file) - 1, 0)
    except OSError:
        return 0


def symbol_output_paths(
    output_root: Path,
    symbol: str,
    pairs: list[tuple[float, float]],
) -> tuple[Path, list[Path]]:
    feature_path = output_root / "features" / f"{symbol}.csv"
    label_paths = [
        output_root / "labeled" / pair_folder_name(tp, sl) / f"{symbol}.csv"
        for tp, sl in pairs
    ]
    return feature_path, label_paths


def symbol_outputs_complete(
    output_root: Path,
    symbol: str,
    pairs: list[tuple[float, float]],
) -> bool:
    feature_path, label_paths = symbol_output_paths(output_root, symbol, pairs)
    return feature_path.exists() and all(path.exists() for path in label_paths)


def format_symbol_result(result: dict) -> str:
    message = result.get("message", "")
    suffix = f" - {message}" if message else ""
    return f"{result['symbol']}: {result['status']} rows={result['rows']}{suffix}"


def init_symbol_worker(context: dict) -> None:
    global _SYMBOL_WORKER_CONTEXT
    _SYMBOL_WORKER_CONTEXT = context


def build_symbol_outputs_worker(task: dict) -> dict:
    context = _SYMBOL_WORKER_CONTEXT
    symbol = task["symbol"]
    index = task["index"]
    symbol_data = task["symbol_data"]
    output_root = Path(context["output_root"])
    features_dir = output_root / "features"
    pairs = context["pairs"]

    feature_path = features_dir / f"{symbol}.csv"
    label_paths = [
        output_root / "labeled" / pair_folder_name(tp, sl) / f"{symbol}.csv"
        for tp, sl in pairs
    ]

    rows = []
    for position in range(context["min_history_rows"] - 1, len(symbol_data)):
        historical_data = symbol_data.iloc[: position + 1]
        try:
            row = build_feature_row(
                symbol=symbol,
                historical_data=historical_data,
                source_position=position,
                sector_columns=context["sector_columns"],
                sector=task["sector"],
                hourly_changes=context["intraday_changes"],
            )
            row.update(calculate_volume_features(historical_data))
            rows.append(row)
        except Exception as exc:
            return {
                "index": index,
                "symbol": symbol,
                "status": "failed",
                "rows": len(rows),
                "message": f"{type(exc).__name__}: {exc}",
            }

    if not rows:
        return {
            "index": index,
            "symbol": symbol,
            "status": "skipped",
            "rows": 0,
            "message": "no feature rows built",
        }

    features = clean_feature_frame(pd.DataFrame(rows))
    feature_output = features.drop(columns=["_source_position"])
    features_dir.mkdir(parents=True, exist_ok=True)
    feature_output.to_csv(feature_path, index=False)

    write_labeled_outputs(
        features=features,
        symbol_data=symbol_data,
        symbol=symbol,
        pairs=pairs,
        horizon=context["horizon"],
        output_root=output_root,
    )

    return {
        "index": index,
        "symbol": symbol,
        "status": "written",
        "rows": len(feature_output),
        "message": "",
    }


def combine_saved_outputs(output_root: Path, pairs: list[tuple[float, float]]) -> None:
    def fill_absent_sector_columns(data: pd.DataFrame) -> pd.DataFrame:
        sector_columns = [column for column in data.columns if column.startswith("sector_")]
        if not sector_columns:
            return data

        missing_values = int(data[sector_columns].isna().sum().sum())
        if missing_values:
            print(f"Filling {missing_values:,} absent sector one-hot values with 0")
            data[sector_columns] = data[sector_columns].fillna(0)
        return data

    feature_paths = sorted((output_root / "features").glob("*.csv"))
    if feature_paths:
        features = pd.concat((pd.read_csv(path) for path in feature_paths), ignore_index=True)
        features = fill_absent_sector_columns(features)
        features.to_parquet(output_root / "intraday_data.parquet", index=False)

    for pair in pairs:
        pair_dir = output_root / "labeled" / pair_folder_name(*pair)
        label_paths = sorted(pair_dir.glob("*.csv"))
        if not label_paths:
            continue
        labeled = pd.concat((pd.read_csv(path) for path in label_paths), ignore_index=True)
        labeled = fill_absent_sector_columns(labeled)
        labeled.to_parquet(output_root / f"intraday_data_{pair_folder_name(*pair)}.parquet", index=False)


def build_massive_intraday_data(
    symbols: list[str] | None = None,
    output_root: str | Path = "intraday_data_massive",
    years: float = DEFAULT_YEARS,
    start: str | None = None,
    end: str | None = None,
    interval: str = DEFAULT_INTERVAL,
    min_history_rows: int = DEFAULT_MIN_HISTORY_ROWS,
    horizon: int = 5,
    pairs: list[tuple[float, float]] | None = None,
    sector_cache: str | Path = "symbol_sectors.csv",
    sector_workers: int = 4,
    api_key: str | None = None,
    api_key_env: str = "MASSIVE_API_KEY",
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    log_requests: bool = False,
    symbol_workers: int = DEFAULT_SYMBOL_WORKERS,
    skip_existing: bool = False,
    reuse_shared_cache: bool = False,
) -> list[dict]:
    if symbols is None:
        symbols = DEFAULT_SYMBOLS
    symbols = [symbol.strip().upper() for symbol in symbols if symbol.strip()]

    if pairs is None:
        pairs = DEFAULT_PAIRS
    pairs = validate_tp_sl_pairs(pairs)
    symbol_workers = max(int(symbol_workers), 1)

    if start is None or end is None:
        default_start, default_end = default_start_end(years)
        start = start or default_start
        end = end or default_end

    key = get_api_key(api_key=api_key, env_name=api_key_env)
    request_counter = MassiveRequestCounter(enabled=log_requests)
    output_root = Path(output_root)
    features_dir = output_root / "features"
    features_dir.mkdir(parents=True, exist_ok=True)

    preview = ", ".join(symbols[:10])
    suffix = "..." if len(symbols) > 10 else ""
    print(f"Symbols: {len(symbols)} ({preview}{suffix})")
    print(f"Source: Massive aggregates start={start} end={end} interval={interval}")
    print(f"Request pause: {request_pause_seconds}s, rate-limit sleep: {rate_limit_sleep_seconds}s")
    print(f"Stock downloads: sequential; symbol build workers: {symbol_workers}")
    print(f"Output: {output_root.resolve()}")

    print("Loading sector map")
    sector_map = load_symbol_sector_map(
        symbols,
        cache_path=Path(sector_cache),
        refresh=False,
        workers=sector_workers,
    )
    sectors_in_data = sorted(sector_map["sector"].dropna().map(normalize_sector).unique())
    sector_columns = [f"sector_{sanitize_column_name(sector)}" for sector in sectors_in_data]

    shared_changes_cache_used = False
    intraday_changes = load_shared_changes_cache(
        output_root,
        start,
        end,
        interval,
        allow_date_mismatch=reuse_shared_cache,
    )
    if intraday_changes is not None:
        shared_changes_cache_used = True
        print(f"Using cached Massive market/sector/crypto changes ({len(intraday_changes)} rows)")
    else:
        print("Downloading Massive market/sector/crypto changes")
        intraday_changes = download_intraday_pct_changes(
            start=start,
            end=end,
            interval=interval,
            api_key=key,
            request_pause_seconds=request_pause_seconds,
            rate_limit_sleep_seconds=rate_limit_sleep_seconds,
            request_counter=request_counter,
        )
        save_shared_changes_cache(output_root, intraday_changes, start, end, interval)

    worker_context = {
        "min_history_rows": min_history_rows,
        "horizon": horizon,
        "pairs": pairs,
        "output_root": str(output_root),
        "sector_columns": sector_columns,
        "intraday_changes": intraday_changes,
    }
    tasks = []
    for index, symbol in enumerate(symbols):
        sector = sector_map.loc[symbol, "sector"] if symbol in sector_map.index else "Unknown"
        tasks.append({
            "index": index,
            "symbol": symbol,
            "sector": normalize_sector(sector),
        })

    results = []

    def record_result(result: dict, progress) -> None:
        results.append(result)
        status = result.get("status")
        message = result.get("message", "")
        if status == "written":
            progress.set_postfix_str(f"{result['symbol']} written rows={result['rows']}", refresh=False)
        elif not (status == "skipped" and message == "already exists"):
            tqdm.write(format_symbol_result(result))
            progress.set_postfix_str(f"{result['symbol']} {status}", refresh=False)
        progress.update(1)

    def skipped_existing_result(task: dict) -> dict:
        feature_path, _ = symbol_output_paths(output_root, task["symbol"], pairs)
        return {
            "index": task["index"],
            "symbol": task["symbol"],
            "status": "skipped",
            "rows": count_csv_rows(feature_path),
            "message": "already exists",
        }

    def download_symbol_task(task: dict, progress) -> dict | None:
        symbol = task["symbol"]
        if skip_existing and symbol_outputs_complete(output_root, symbol, pairs):
            record_result(skipped_existing_result(task), progress)
            return None

        try:
            raw_symbol_data = download_massive_aggregates(
                ticker=symbol,
                start=start,
                end=end,
                interval=interval,
                api_key=key,
                regular_hours_only=True,
                request_pause_seconds=request_pause_seconds,
                rate_limit_sleep_seconds=rate_limit_sleep_seconds,
                request_counter=request_counter,
            )
        except Exception as exc:
            record_result({
                "index": task["index"],
                "symbol": symbol,
                "status": "failed",
                "rows": 0,
                "message": f"download failed: {type(exc).__name__}: {exc}",
            }, progress)
            return None

        symbol_data = prepare_ohlcv_data(raw_symbol_data)
        if symbol_data is None or len(symbol_data) < min_history_rows + horizon:
            raw_rows = 0 if symbol_data is None else len(symbol_data)
            record_result({
                "index": task["index"],
                "symbol": symbol,
                "status": "skipped",
                "rows": 0,
                "message": (
                    f"missing data or not enough intraday rows "
                    f"(got {raw_rows}, need {min_history_rows + horizon})"
                ),
            }, progress)
            return None

        task = task.copy()
        task["symbol_data"] = symbol_data
        return task

    def result_from_future(task: dict, future) -> dict:
        try:
            return future.result()
        except Exception as exc:
            return {
                "index": task["index"],
                "symbol": task["symbol"],
                "status": "failed",
                "rows": 0,
                "message": f"worker crashed: {type(exc).__name__}: {exc}",
            }

    with tqdm(total=len(tasks), desc="symbols", unit="symbol", smoothing=0) as progress:
        if symbol_workers == 1:
            init_symbol_worker(worker_context)
            for task in tasks:
                build_task = download_symbol_task(task, progress)
                if build_task is None:
                    continue
                try:
                    result = build_symbol_outputs_worker(build_task)
                except Exception as exc:
                    result = {
                        "index": task["index"],
                        "symbol": task["symbol"],
                        "status": "failed",
                        "rows": 0,
                        "message": f"worker crashed: {type(exc).__name__}: {exc}",
                    }
                record_result(result, progress)
        else:
            max_pending = max(symbol_workers * 2, symbol_workers)
            with ProcessPoolExecutor(
                max_workers=symbol_workers,
                initializer=init_symbol_worker,
                initargs=(worker_context,),
            ) as executor:
                futures = {}

                def collect_one_finished() -> None:
                    future = next(as_completed(futures))
                    task = futures.pop(future)
                    record_result(result_from_future(task, future), progress)

                for task in tasks:
                    while len(futures) >= max_pending:
                        collect_one_finished()

                    build_task = download_symbol_task(task, progress)
                    if build_task is None:
                        continue

                    future = executor.submit(build_symbol_outputs_worker, build_task)
                    futures[future] = task

                while futures:
                    collect_one_finished()

    results = sorted(results, key=lambda result: result["index"])
    for result in results:
        result.pop("index", None)

    combine_saved_outputs(output_root, pairs)
    total_request_count = request_counter.total

    metadata = {
        "source": "massive",
        "symbols": symbols,
        "start": start,
        "end": end,
        "years": years,
        "interval": interval,
        "min_history_rows": min_history_rows,
        "horizon": horizon,
        "pairs": pairs,
        "request_pause_seconds": request_pause_seconds,
        "rate_limit_sleep_seconds": rate_limit_sleep_seconds,
        "symbol_workers": symbol_workers,
        "stock_downloads": "sequential",
        "skip_existing": skip_existing,
        "reuse_shared_cache": reuse_shared_cache,
        "shared_changes_cache_used": shared_changes_cache_used,
        "shared_changes_cache_file": SHARED_CHANGES_CACHE_NAME,
        "massive_http_requests": total_request_count,
        "volume_bars": VOLUME_BARS,
        "volume_periods": VOLUME_PERIODS,
        "sector_columns": sector_columns,
        "change_columns": list(intraday_changes.columns),
    }
    with open(output_root / "metadata.json", "w", encoding="utf-8") as file:
        json.dump(metadata, file, indent=2)

    print(f"Massive HTTP requests made: {total_request_count}")

    return results


def print_summary(results: list[dict]) -> None:
    print()
    print("Summary")
    print("-" * 72)
    for result in results:
        print(f"{result['symbol']:8} {result['status']:12} rows={result['rows']:<6} {result['message']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build intraday feature and labeled datasets from Massive aggregates.")
    parser.add_argument("--symbols", nargs="*")
    parser.add_argument("--symbols-file", default=DEFAULT_SYMBOLS_FILE)
    parser.add_argument("--output-root", default="intraday_data_massive")
    parser.add_argument("--years", type=float, default=DEFAULT_YEARS)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--interval", default=DEFAULT_INTERVAL)
    parser.add_argument("--min-history-rows", type=int, default=DEFAULT_MIN_HISTORY_ROWS)
    parser.add_argument("--horizon", type=int, default=5)
    parser.add_argument("--pairs", nargs="*", type=parse_tp_sl_pair, default=DEFAULT_PAIRS)
    parser.add_argument("--sector-cache", default="symbol_sectors.csv")
    parser.add_argument("--sector-workers", type=int, default=4)
    parser.add_argument("--api-key-env", default="MASSIVE_API_KEY")
    parser.add_argument("--request-pause-seconds", type=float, default=DEFAULT_REQUEST_PAUSE_SECONDS)
    parser.add_argument("--rate-limit-sleep-seconds", type=float, default=DEFAULT_RATE_LIMIT_SLEEP_SECONDS)
    parser.add_argument("--log-requests", action="store_true")
    parser.add_argument("--symbol-workers", type=int, default=DEFAULT_SYMBOL_WORKERS)
    parser.add_argument("--skip-existing", action="store_true")
    parser.add_argument("--reuse-shared-cache", action="store_true")
    args = parser.parse_args()

    symbols = args.symbols
    if symbols is None and args.symbols_file:
        symbols_path = Path(args.symbols_file)
        symbols = load_symbols_file(symbols_path) if symbols_path.exists() else DEFAULT_SYMBOLS

    results = build_massive_intraday_data(
        symbols=symbols,
        output_root=args.output_root,
        years=args.years,
        start=args.start,
        end=args.end,
        interval=args.interval,
        min_history_rows=args.min_history_rows,
        horizon=args.horizon,
        pairs=args.pairs,
        sector_cache=args.sector_cache,
        sector_workers=args.sector_workers,
        api_key_env=args.api_key_env,
        request_pause_seconds=args.request_pause_seconds,
        rate_limit_sleep_seconds=args.rate_limit_sleep_seconds,
        log_requests=args.log_requests,
        symbol_workers=args.symbol_workers,
        skip_existing=args.skip_existing,
        reuse_shared_cache=args.reuse_shared_cache,
    )
    print_summary(results)


if __name__ == "__main__":
    main()
