from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from build_massive_intraday_data import (
    DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    DEFAULT_REQUEST_PAUSE_SECONDS,
    download_massive_aggregates,
    get_api_key,
    prepare_ohlcv_data,
)
from label_historical_data import parse_tp_sl_pair, pair_folder_name, validate_tp_sl_pairs


DEFAULT_PAIRS = [(0.5, 0.25), (0.75, 0.35), (1.0, 0.5)]


def read_symbols(features_dir: Path, symbols: list[str] | None) -> list[str]:
    if symbols:
        return [symbol.strip().upper() for symbol in symbols if symbol.strip()]

    return sorted(path.stem.upper() for path in features_dir.glob("*.csv"))


def normalize_feature_dates(feature_data: pd.DataFrame) -> pd.Series:
    if "date" not in feature_data.columns:
        raise ValueError("feature CSV must contain a date column")

    dates = pd.to_datetime(feature_data["date"], utc=True, errors="coerce")
    return dates.dt.tz_convert(None)


def label_for_position(
    prices: pd.DataFrame,
    entry_position: int,
    tp: float,
    sl: float,
    horizon: int,
) -> int | None:
    if entry_position + horizon >= len(prices):
        return None

    entry_close = prices["Close"].iloc[entry_position]
    if pd.isna(entry_close) or entry_close <= 0:
        return None

    tp_price = entry_close * (1 + tp / 100)
    sl_price = entry_close * (1 - sl / 100)
    future_prices = prices.iloc[entry_position + 1: entry_position + 1 + horizon]

    if len(future_prices) < horizon:
        return None

    for _, future_row in future_prices.iterrows():
        hit_tp = future_row["High"] >= tp_price
        hit_sl = future_row["Low"] <= sl_price

        if hit_tp and hit_sl:
            return 0
        if hit_sl:
            return 0
        if hit_tp:
            return 1

    return 0


def add_labels(
    feature_data: pd.DataFrame,
    prices: pd.DataFrame,
    tp: float,
    sl: float,
    horizon: int,
) -> pd.DataFrame:
    feature_data = feature_data.drop(columns=["label"], errors="ignore")
    feature_dates = normalize_feature_dates(feature_data)
    price_position_by_timestamp = {
        timestamp: position
        for position, timestamp in enumerate(prices.index)
    }

    keep_positions = []
    labels = []
    for row_position, row_timestamp in enumerate(feature_dates):
        if pd.isna(row_timestamp) or row_timestamp not in price_position_by_timestamp:
            continue

        label = label_for_position(
            prices=prices,
            entry_position=price_position_by_timestamp[row_timestamp],
            tp=tp,
            sl=sl,
            horizon=horizon,
        )
        if label is None:
            continue

        keep_positions.append(row_position)
        labels.append(label)

    labeled = feature_data.iloc[keep_positions].copy()
    labeled["label"] = labels
    return labeled


def relabel_massive_intraday_features(
    features_dir: str | Path,
    output_root: str | Path,
    tp_sl_pairs: list[tuple[float, float]] | None = None,
    horizon: int = 3,
    interval: str = "5m",
    years: float = 3.0,
    start: str | None = None,
    end: str | None = None,
    symbols: list[str] | None = None,
    api_key: str | None = None,
    api_key_env: str = "MASSIVE_API_KEY",
    request_pause_seconds: float = DEFAULT_REQUEST_PAUSE_SECONDS,
    rate_limit_sleep_seconds: float = DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
) -> list[dict]:
    if horizon <= 0:
        raise ValueError("horizon must be greater than 0")

    features_dir = Path(features_dir)
    output_root = Path(output_root)
    pairs = validate_tp_sl_pairs(tp_sl_pairs or DEFAULT_PAIRS)
    symbols = read_symbols(features_dir, symbols)
    key = get_api_key(api_key=api_key, env_name=api_key_env)

    if not symbols:
        raise ValueError(f"no feature CSVs found in {features_dir}")

    labeled_by_pair = {pair: [] for pair in pairs}
    results = []

    print(f"Features: {features_dir}")
    print(f"Output: {output_root.resolve()}")
    print(f"Symbols: {symbols}")
    print(f"Interval: {interval}, horizon: {horizon}, pairs: {pairs}")

    for symbol in tqdm(symbols, desc="symbols", unit="symbol"):
        feature_path = features_dir / f"{symbol}.csv"
        if not feature_path.exists():
            results.append({
                "symbol": symbol,
                "status": "missing_features",
                "rows": 0,
                "message": str(feature_path),
            })
            continue

        feature_data = pd.read_csv(feature_path)
        feature_dates = normalize_feature_dates(feature_data).dropna()
        if feature_dates.empty:
            results.append({
                "symbol": symbol,
                "status": "bad_dates",
                "rows": 0,
                "message": "no valid feature dates",
            })
            continue

        download_start = start or feature_dates.min().date().isoformat()
        download_end = end or (feature_dates.max() + pd.Timedelta(days=7)).date().isoformat()

        try:
            raw_prices = download_massive_aggregates(
                ticker=symbol,
                start=download_start,
                end=download_end,
                interval=interval,
                api_key=key,
                regular_hours_only=True,
                request_pause_seconds=request_pause_seconds,
                rate_limit_sleep_seconds=rate_limit_sleep_seconds,
            )
            prices = prepare_ohlcv_data(raw_prices)
        except Exception as exc:
            results.append({
                "symbol": symbol,
                "status": "download_failed",
                "rows": 0,
                "message": f"{type(exc).__name__}: {exc}",
            })
            continue

        if prices is None or prices.empty:
            results.append({
                "symbol": symbol,
                "status": "missing_prices",
                "rows": 0,
                "message": "",
            })
            continue

        pair_counts = {}
        for pair in pairs:
            tp, sl = pair
            labeled = add_labels(
                feature_data=feature_data,
                prices=prices,
                tp=tp,
                sl=sl,
                horizon=horizon,
            )
            pair_dir = output_root / "labeled" / pair_folder_name(tp, sl)
            pair_dir.mkdir(parents=True, exist_ok=True)
            labeled.to_csv(pair_dir / f"{symbol}.csv", index=False)
            labeled_by_pair[pair].append(labeled)
            pair_counts[pair_folder_name(tp, sl)] = int(len(labeled))

        results.append({
            "symbol": symbol,
            "status": "labeled",
            "rows": int(len(feature_data)),
            "message": json.dumps(pair_counts),
        })

    for pair, frames in labeled_by_pair.items():
        if not frames:
            continue
        combined = pd.concat(frames, ignore_index=True)
        combined.to_parquet(output_root / f"intraday_data_{pair_folder_name(*pair)}.parquet", index=False)

    metadata = {
        "source_features": str(features_dir),
        "source_prices": "massive",
        "symbols": symbols,
        "interval": interval,
        "horizon": horizon,
        "years": years,
        "start": start,
        "end": end,
        "pairs": pairs,
        "request_pause_seconds": request_pause_seconds,
        "rate_limit_sleep_seconds": rate_limit_sleep_seconds,
    }
    output_root.mkdir(parents=True, exist_ok=True)
    with open(output_root / "metadata.json", "w", encoding="utf-8") as file:
        json.dump(metadata, file, indent=2)

    return results


def print_summary(results: list[dict]) -> None:
    print()
    print("Summary")
    print("-" * 72)
    for result in results:
        print(f"{result['symbol']:8} {result['status']:16} rows={result['rows']:<7} {result['message']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Relabel existing intraday feature CSVs with Massive OHLC data.")
    parser.add_argument("--features-dir", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--pairs", nargs="*", type=parse_tp_sl_pair, default=DEFAULT_PAIRS)
    parser.add_argument("--horizon", type=int, default=3)
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--years", type=float, default=3.0)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--symbols", nargs="*")
    parser.add_argument("--api-key-env", default="MASSIVE_API_KEY")
    parser.add_argument("--request-pause-seconds", type=float, default=DEFAULT_REQUEST_PAUSE_SECONDS)
    parser.add_argument("--rate-limit-sleep-seconds", type=float, default=DEFAULT_RATE_LIMIT_SLEEP_SECONDS)
    args = parser.parse_args()

    results = relabel_massive_intraday_features(
        features_dir=args.features_dir,
        output_root=args.output_root,
        tp_sl_pairs=args.pairs,
        horizon=args.horizon,
        interval=args.interval,
        years=args.years,
        start=args.start,
        end=args.end,
        symbols=args.symbols,
        api_key_env=args.api_key_env,
        request_pause_seconds=args.request_pause_seconds,
        rate_limit_sleep_seconds=args.rate_limit_sleep_seconds,
    )
    print_summary(results)


if __name__ == "__main__":
    main()
