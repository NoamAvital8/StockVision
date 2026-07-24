from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from tqdm import tqdm

import stock_features as sf
from enrich_sector_features import (
    SECTOR_TO_ETF,
    load_symbol_sector_map,
    normalize_sector,
    sanitize_column_name,
)
from label_historical_data import parse_tp_sl_pair, pair_folder_name, validate_tp_sl_pairs


DEFAULT_SYMBOLS = ["TSLA", "AAPL", "MSFT", "GOOG", "NVDA"]
DEFAULT_PAIRS = [(1, 0.5), (2, 1), (3, 1.5)]
DEFAULT_INTERVAL = "60m"
DEFAULT_MIN_HISTORY_ROWS = 300
PERIODS = [20, 50, 150]
MARKET_TICKERS = {
    "spy": "SPY",
    "qqq": "QQQ",
    "bitcoin": "BTC-USD",
    "ethereum": "ETH-USD",
}


def normalize_datetime_index(index) -> pd.DatetimeIndex:
    normalized = pd.to_datetime(index, utc=True, errors="coerce")
    normalized = pd.DatetimeIndex(normalized).dropna()
    return normalized.tz_convert(None)


def download_hourly_data(symbols: list[str], period: str, interval: str) -> pd.DataFrame | None:
    try:
        data = yf.download(
            symbols,
            period=period,
            interval=interval,
            auto_adjust=True,
            actions=False,
            progress=True,
            multi_level_index=False,
            group_by="ticker",
            threads=True,
        )
    except Exception as exc:
        print(f"Error downloading hourly stock data: {exc}")
        return None

    if data is None or data.empty:
        return None

    return data


def extract_symbol_data(downloaded_data: pd.DataFrame | None, symbol: str) -> pd.DataFrame | None:
    if downloaded_data is None:
        return None

    required_cols = {"Open", "High", "Low", "Close"}

    direct = downloaded_data.get(symbol) if hasattr(downloaded_data, "get") else None
    if isinstance(direct, pd.DataFrame):
        direct = direct.dropna(how="all")
        if required_cols.issubset(direct.columns):
            return direct

    if not isinstance(downloaded_data, pd.DataFrame):
        return None

    if required_cols.issubset(downloaded_data.columns):
        return downloaded_data.dropna(how="all")

    if not isinstance(downloaded_data.columns, pd.MultiIndex):
        return None

    columns = downloaded_data.columns
    if symbol in columns.get_level_values(0):
        data = downloaded_data.xs(symbol, axis=1, level=0, drop_level=True).dropna(how="all")
        if required_cols.issubset(data.columns):
            return data

    last_level = columns.nlevels - 1
    if symbol in columns.get_level_values(last_level):
        data = downloaded_data.xs(symbol, axis=1, level=last_level, drop_level=True).dropna(how="all")
        if required_cols.issubset(data.columns):
            return data

    return None


def prepare_ohlc_data(data: pd.DataFrame | None) -> pd.DataFrame | None:
    if data is None or data.empty:
        return None

    required_cols = ["Open", "High", "Low", "Close"]
    if not set(required_cols).issubset(data.columns):
        return None

    prepared = data[required_cols].copy()
    prepared.index = normalize_datetime_index(prepared.index)
    prepared = prepared.groupby(level=0).last().sort_index()

    for column in required_cols:
        prepared[column] = pd.to_numeric(prepared[column], errors="coerce")

    prepared = prepared.dropna(subset=required_cols)
    if prepared.empty:
        return None

    return prepared


def download_hourly_pct_changes(period: str, interval: str) -> pd.DataFrame:
    tickers = {**MARKET_TICKERS, **{ticker.lower(): ticker for ticker in sorted(set(SECTOR_TO_ETF.values()))}}

    data = yf.download(
        list(tickers.values()),
        period=period,
        interval=interval,
        auto_adjust=True,
        actions=False,
        progress=True,
        group_by="column",
        threads=True,
    )

    if data is None or data.empty:
        raise RuntimeError("no hourly market/sector data downloaded")

    close = data["Close"] if isinstance(data.columns, pd.MultiIndex) else data
    reverse_names = {ticker: name for name, ticker in tickers.items()}
    close = close.rename(columns=reverse_names)

    pct_changes = pd.DataFrame({
        column: close[column].dropna().pct_change(fill_method=None) * 100
        for column in close.columns
    }).reindex(close.index).ffill().fillna(0)

    pct_changes.index = normalize_datetime_index(pct_changes.index)
    pct_changes = pct_changes.groupby(level=0).last().sort_index()

    rename_map = {}
    for column in pct_changes.columns:
        if column in MARKET_TICKERS:
            rename_map[column] = f"market_{column}_pct_change"
        elif column.startswith("xl"):
            rename_map[column] = f"sector_etf_{column}_pct_change"
        else:
            rename_map[column] = f"market_{column}_pct_change"

    return pct_changes.rename(columns=rename_map)


def pct_distance(current_value, reference_value) -> float:
    if reference_value is None or pd.isna(reference_value) or reference_value == 0:
        return math.nan
    return 100 * (current_value / reference_value - 1)


def calculate_ohlc_bar_pct(data: pd.DataFrame, bars: int = 20) -> dict:
    result = {}
    if data is None or len(data) < bars + 1:
        return result

    for bar in range(bars):
        current_index = len(data) - 1 - bar
        previous_index = current_index - 1
        previous_close = data["Close"].iloc[previous_index]

        for column in ["Open", "Close", "High", "Low"]:
            current_value = data[column].iloc[current_index]
            key = f"{column.lower()}_{bar}_bars_ago_pct"
            if pd.isna(previous_close) or previous_close == 0:
                result[key] = math.nan
            else:
                result[key] = 100 * (current_value - previous_close) / previous_close

    return result


def get_latest_changes(changes: pd.DataFrame, timestamp: pd.Timestamp) -> dict:
    if changes is None or changes.empty:
        return {}

    position = changes.index.searchsorted(timestamp, side="right") - 1
    if position < 0:
        return {column: 0 for column in changes.columns}

    return changes.iloc[position].to_dict()


def add_time_features(row: dict, timestamp: pd.Timestamp) -> None:
    utc_timestamp = pd.Timestamp(timestamp)
    if utc_timestamp.tzinfo is None:
        utc_timestamp = utc_timestamp.tz_localize("UTC")
    else:
        utc_timestamp = utc_timestamp.tz_convert("UTC")

    ny_timestamp = utc_timestamp.tz_convert("America/New_York")

    for weekday in range(5):
        row[f"weekday_{weekday}"] = int(ny_timestamp.weekday() == weekday)

    for hour in range(9, 17):
        row[f"ny_hour_{hour}"] = int(ny_timestamp.hour == hour)


def clean_feature_frame(data: pd.DataFrame) -> pd.DataFrame:
    data = data.replace([np.inf, -np.inf], np.nan)
    for column in data.columns:
        if column in {"symbol", "date"}:
            continue
        data[column] = pd.to_numeric(data[column], errors="coerce").fillna(0)
    return data


def build_feature_row(
    symbol: str,
    historical_data: pd.DataFrame,
    source_position: int,
    sector_columns: list[str],
    sector: str,
    hourly_changes: pd.DataFrame,
) -> dict:
    timestamp = pd.Timestamp(historical_data.index[-1])
    latest_close = historical_data["Close"].iloc[-1]

    atr = sf.calculate_atr_pct(historical_data)
    rsi = sf.calculate_rsi(historical_data, return_all_data=False)
    cci = sf.calculate_cci(historical_data, return_all_data=False)

    smas = {}
    smas_change = {}
    emas = {}
    emas_change = {}
    for period in PERIODS:
        smas[period] = sf.calculate_sma(historical_data, period)
        smas_change[period] = sf.calculate_sma_change(historical_data, period)
        emas[period] = sf.calculate_ema(historical_data, period)
        emas_change[period] = sf.calculate_ema_change(historical_data, period)

    row = {
        "symbol": symbol,
        "date": timestamp.isoformat(),
        "_source_position": source_position,
        "gap": sf.calculate_gap_n_days(historical_data),
        "sma_50_over_sma_150": int(smas[50] > smas[150]),
        "performance_5": sf.calculate_performance_last_n_business_days(historical_data, 5),
        "performance_25": sf.calculate_performance_last_n_business_days(historical_data, 25),
        "atr": atr,
        "rsi": rsi,
        "rsi_over_70": int(rsi > 70),
        "rsi_under_30": int(rsi < 30),
        "cci": cci,
        "cci_over_100": int(cci > 100),
        "cci_under_minus_100": int(cci < -100),
    }

    for period in PERIODS:
        row[f"sma_{period}"] = pct_distance(latest_close, smas[period])
        row[f"sma_{period}_change"] = smas_change[period]
        row[f"ema_{period}"] = pct_distance(latest_close, emas[period])
        row[f"ema_{period}_change"] = emas_change[period]

    row.update(calculate_ohlc_bar_pct(historical_data, bars=20))
    row.update(get_latest_changes(hourly_changes, timestamp))

    for column in sector_columns:
        row[column] = 0
    row[f"sector_{sanitize_column_name(sector)}"] = 1

    add_time_features(row, timestamp)
    return row


def label_for_position(data: pd.DataFrame, position: int, tp: float, sl: float, horizon: int) -> int | None:
    if position + horizon >= len(data):
        return None

    entry_close = data["Close"].iloc[position]
    if pd.isna(entry_close) or entry_close <= 0:
        return None

    tp_price = entry_close * (1 + tp / 100)
    sl_price = entry_close * (1 - sl / 100)
    future_data = data.iloc[position + 1: position + 1 + horizon]

    if len(future_data) < horizon:
        return None

    for _, future_row in future_data.iterrows():
        hit_tp = future_row["High"] >= tp_price
        hit_sl = future_row["Low"] <= sl_price

        if hit_tp and hit_sl:
            return 0
        if hit_sl:
            return 0
        if hit_tp:
            return 1

    return 0


def write_labeled_outputs(
    features: pd.DataFrame,
    symbol_data: pd.DataFrame,
    symbol: str,
    pairs: list[tuple[float, float]],
    horizon: int,
    output_root: Path,
) -> dict[tuple[float, float], pd.DataFrame]:
    labeled_by_pair = {}

    for tp, sl in pairs:
        labels = []
        keep_rows = []

        for row_index, position in enumerate(features["_source_position"].to_numpy()):
            label = label_for_position(symbol_data, int(position), tp, sl, horizon)
            if label is None:
                continue
            keep_rows.append(row_index)
            labels.append(label)

        labeled = features.iloc[keep_rows].drop(columns=["_source_position"]).copy()
        labeled["label"] = labels
        labeled = clean_feature_frame(labeled)

        pair_dir = output_root / "labeled" / pair_folder_name(tp, sl)
        pair_dir.mkdir(parents=True, exist_ok=True)
        labeled.to_csv(pair_dir / f"{symbol}.csv", index=False)
        labeled_by_pair[(tp, sl)] = labeled

    return labeled_by_pair


def build_hourly_data(
    symbols: list[str] | None = None,
    output_root: str | Path = "hourly_data",
    period: str = "1y",
    interval: str = DEFAULT_INTERVAL,
    min_history_rows: int = DEFAULT_MIN_HISTORY_ROWS,
    horizon: int = 5,
    pairs: list[tuple[float, float]] | None = None,
    sector_cache: str | Path = "symbol_sectors.csv",
    sector_workers: int = 4,
) -> list[dict]:
    if symbols is None:
        symbols = DEFAULT_SYMBOLS
    symbols = [symbol.strip().upper() for symbol in symbols if symbol.strip()]

    if pairs is None:
        pairs = DEFAULT_PAIRS
    pairs = validate_tp_sl_pairs(pairs)

    output_root = Path(output_root)
    features_dir = output_root / "features"
    features_dir.mkdir(parents=True, exist_ok=True)

    print(f"Symbols: {symbols}")
    print(f"Downloading hourly stock data period={period} interval={interval}")
    downloaded_data = download_hourly_data(symbols, period=period, interval=interval)
    if downloaded_data is None or downloaded_data.empty:
        raise RuntimeError("no hourly stock data downloaded")

    print("Loading sector map")
    sector_map = load_symbol_sector_map(
        symbols,
        cache_path=Path(sector_cache),
        refresh=False,
        workers=sector_workers,
    )
    sectors_in_data = sorted(sector_map["sector"].dropna().map(normalize_sector).unique())
    sector_columns = [f"sector_{sanitize_column_name(sector)}" for sector in sectors_in_data]

    print(f"Downloading hourly market/sector changes period={period} interval={interval}")
    hourly_changes = download_hourly_pct_changes(period=period, interval=interval)

    all_features = []
    all_labeled = {pair: [] for pair in pairs}
    results = []

    for symbol in tqdm(symbols, desc="symbols", unit="symbol"):
        raw_symbol_data = extract_symbol_data(downloaded_data, symbol)
        symbol_data = prepare_ohlc_data(raw_symbol_data)

        if symbol_data is None or len(symbol_data) < min_history_rows + horizon:
            results.append({
                "symbol": symbol,
                "status": "skipped",
                "rows": 0,
                "message": "missing data or not enough hourly rows",
            })
            continue

        sector = sector_map.loc[symbol, "sector"] if symbol in sector_map.index else "Unknown"
        sector = normalize_sector(sector)

        rows = []
        for position in range(min_history_rows - 1, len(symbol_data)):
            historical_data = symbol_data.iloc[: position + 1]
            try:
                rows.append(build_feature_row(
                    symbol=symbol,
                    historical_data=historical_data,
                    source_position=position,
                    sector_columns=sector_columns,
                    sector=sector,
                    hourly_changes=hourly_changes,
                ))
            except Exception as exc:
                results.append({
                    "symbol": symbol,
                    "status": "failed",
                    "rows": len(rows),
                    "message": f"{type(exc).__name__}: {exc}",
                })
                rows = []
                break

        if not rows:
            continue

        features = clean_feature_frame(pd.DataFrame(rows))
        feature_output = features.drop(columns=["_source_position"])
        feature_output.to_csv(features_dir / f"{symbol}.csv", index=False)
        all_features.append(feature_output)

        labeled_by_pair = write_labeled_outputs(
            features=features,
            symbol_data=symbol_data,
            symbol=symbol,
            pairs=pairs,
            horizon=horizon,
            output_root=output_root,
        )

        for pair, labeled in labeled_by_pair.items():
            all_labeled[pair].append(labeled)

        results.append({
            "symbol": symbol,
            "status": "written",
            "rows": len(feature_output),
            "message": "",
        })

    if all_features:
        all_features_frame = pd.concat(all_features, ignore_index=True)
        all_features_frame.to_parquet(output_root / "hourly_data.parquet", index=False)

    for pair, frames in all_labeled.items():
        if not frames:
            continue
        combined = pd.concat(frames, ignore_index=True)
        combined.to_parquet(output_root / f"hourly_data_{pair_folder_name(*pair)}.parquet", index=False)

    metadata = {
        "symbols": symbols,
        "period": period,
        "interval": interval,
        "min_history_rows": min_history_rows,
        "horizon": horizon,
        "pairs": pairs,
        "sector_columns": sector_columns,
        "market_change_columns": list(hourly_changes.columns),
    }
    with open(output_root / "metadata.json", "w", encoding="utf-8") as file:
        json.dump(metadata, file, indent=2)

    return results


def print_summary(results: list[dict]) -> None:
    print()
    print("Summary")
    print("-" * 72)
    for result in results:
        print(f"{result['symbol']:8} {result['status']:12} rows={result['rows']:<6} {result['message']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build hourly feature and labeled datasets for per-symbol LSTM tests.")
    parser.add_argument("--symbols", nargs="*", default=DEFAULT_SYMBOLS)
    parser.add_argument("--output-root", default="hourly_data")
    parser.add_argument("--period", default="1y")
    parser.add_argument("--interval", default=DEFAULT_INTERVAL)
    parser.add_argument("--min-history-rows", type=int, default=DEFAULT_MIN_HISTORY_ROWS)
    parser.add_argument("--horizon", type=int, default=5)
    parser.add_argument("--pairs", nargs="*", type=parse_tp_sl_pair, default=DEFAULT_PAIRS)
    parser.add_argument("--sector-cache", default="symbol_sectors.csv")
    parser.add_argument("--sector-workers", type=int, default=4)
    args = parser.parse_args()

    results = build_hourly_data(
        symbols=args.symbols,
        output_root=args.output_root,
        period=args.period,
        interval=args.interval,
        min_history_rows=args.min_history_rows,
        horizon=args.horizon,
        pairs=args.pairs,
        sector_cache=args.sector_cache,
        sector_workers=args.sector_workers,
    )
    print_summary(results)


if __name__ == "__main__":
    main()
