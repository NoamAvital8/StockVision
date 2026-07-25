from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from tqdm import tqdm

from live_intraday_pipeline import (
    REQUIRED_HISTORY_BARS,
    SHARED_TICKERS,
    ModelBundle,
    SharedMarketState,
    SymbolFeatureState,
    YahooFiveMinuteProvider,
    load_sector_map,
    pair_definitions_json,
    read_symbol_files,
    write_json,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark a two-fetch, stateful Yahoo 5-minute feature and CPU "
            "inference cycle for the frozen 220-stock model ensemble."
        )
    )
    parser.add_argument(
        "--symbols-files",
        nargs="+",
        type=Path,
        default=[Path("stocks.txt"), Path("20_more_symbols.txt")],
    )
    parser.add_argument(
        "--symbols",
        nargs="*",
        help="Optional symbol subset, for example --symbols AAPL MSFT.",
    )
    parser.add_argument(
        "--sector-cache",
        type=Path,
        default=Path("symbol_sectors.csv"),
    )
    parser.add_argument(
        "--model-artifacts-root",
        type=Path,
        default=Path("model_artifacts"),
    )
    parser.add_argument(
        "--intraday-root",
        type=Path,
        default=Path("intraday_data_200stocks_5m_h3"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("live_benchmark_results"),
    )
    parser.add_argument("--warmup-period", default="60d")
    parser.add_argument("--latest-period", default="1d")
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--chunk-size", type=int, default=50)
    parser.add_argument("--yahoo-threads", type=int, default=8)
    parser.add_argument("--torch-threads", type=int, default=6)
    parser.add_argument("--model-batch-size", type=int, default=4096)
    parser.add_argument("--parity-tolerance", type=float, default=1e-5)
    parser.add_argument("--prediction-tolerance", type=float, default=1e-4)
    parser.add_argument(
        "--skip-feature-parity",
        action="store_true",
        help="Skip the reference builder comparison, which is excluded from live timing.",
    )
    parser.add_argument(
        "--skip-saved-prediction-check",
        action="store_true",
        help="Skip verification against one saved AAPL test prediction per pair.",
    )
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if args.chunk_size <= 0:
        raise ValueError("chunk-size must be greater than zero")
    if args.yahoo_threads <= 0 or args.torch_threads <= 0:
        raise ValueError("thread counts must be greater than zero")
    if args.model_batch_size <= 0:
        raise ValueError("model-batch-size must be greater than zero")
    if args.parity_tolerance < 0 or args.prediction_tolerance < 0:
        raise ValueError("tolerances cannot be negative")


def selected_symbols(args: argparse.Namespace) -> list[str]:
    available = read_symbol_files(args.symbols_files)
    if not args.symbols:
        return available

    requested = {
        str(symbol).strip().upper()
        for symbol in args.symbols
        if str(symbol).strip()
    }
    missing = sorted(requested.difference(available))
    if missing:
        raise ValueError(f"requested symbols are absent from symbol files: {missing}")
    return [symbol for symbol in available if symbol in requested]


def one_row_frame(candle: pd.Series) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                column: float(candle[column])
                for column in ("Open", "High", "Low", "Close", "Volume")
            }
        ],
        index=[pd.Timestamp(candle.name)],
    )


def latest_candidate(
    state: SymbolFeatureState,
    downloaded: pd.DataFrame | None,
    fallback: pd.Series | None,
) -> tuple[pd.Series | None, bool, int]:
    last_history_timestamp = state.history.index[-1]
    new_rows = pd.DataFrame()
    if downloaded is not None and not downloaded.empty:
        new_rows = downloaded[downloaded.index > last_history_timestamp].copy()

    used_fallback = False
    if new_rows.empty and fallback is not None:
        fallback_timestamp = pd.Timestamp(fallback.name)
        if fallback_timestamp > last_history_timestamp:
            new_rows = one_row_frame(fallback)
            used_fallback = True

    if new_rows.empty:
        return None, used_fallback, 0

    catchup_rows = len(new_rows) - 1
    if catchup_rows:
        state.catch_up(new_rows.iloc[:-1])

    candle = new_rows.iloc[-1].copy()
    candle.name = new_rows.index[-1]
    return candle, used_fallback, catchup_rows


def print_timing_summary(timings: dict[str, float]) -> None:
    print()
    print("Timing")
    print("-" * 84)
    order = [
        "model_loading_seconds",
        "saved_prediction_check_seconds",
        "warmup_fetch_seconds",
        "state_precompute_seconds",
        "latest_fetch_seconds",
        "shared_update_seconds",
        "feature_finalization_seconds",
        "feature_parity_check_seconds",
        "tp_0p75_sl_0p35_base_inference_seconds",
        "tp_0p75_sl_0p35_meta_inference_seconds",
        "tp_1_sl_0p5_base_inference_seconds",
        "tp_1_sl_0p5_meta_inference_seconds",
        "inference_total_seconds",
        "output_write_seconds",
        "steady_cycle_seconds",
        "cold_start_seconds",
        "benchmark_wall_seconds",
    ]
    for name in order:
        if name in timings:
            print(f"{name:48} {timings[name]:10.3f}s")


def print_signal_summary(results: pd.DataFrame) -> None:
    print()
    print("Inference")
    print("-" * 112)
    for pair, pair_frame in results.groupby("pair", sort=False):
        buys = pair_frame[pair_frame["buy"]]
        print(
            f"{pair:24} rows={len(pair_frame):3d} "
            f"BUY={len(buys):3d} "
            f"max_meta={pair_frame['meta_score'].max():.6f}"
        )

    buys = results[results["buy"]].sort_values(
        ["pair", "meta_score"],
        ascending=[True, False],
    )
    print()
    print("BUY signals")
    print("-" * 112)
    if buys.empty:
        print("No BUY signals at the configured precision-first cutoffs.")
        return

    columns = [
        "symbol",
        "pair",
        "candle_time",
        "mlp_score",
        "cnn_score",
        "xgboost_score",
        "gru_score",
        "linear_score",
        "meta_score",
        "cutoff",
    ]
    print(
        buys[columns].to_string(
            index=False,
            formatters={
                column: "{:.6f}".format
                for column in columns
                if column.endswith("_score") or column == "cutoff"
            },
        )
    )


def run_benchmark(args: argparse.Namespace) -> tuple[pd.DataFrame, dict]:
    validate_args(args)
    symbols = selected_symbols(args)
    sector_map = load_sector_map(args.sector_cache)
    shared_symbols = sorted(set(SHARED_TICKERS.values()))
    requested_downloads = sorted(set([*symbols, *shared_symbols]))
    timings: dict[str, float] = {}
    benchmark_started = time.perf_counter()

    print(f"Symbols: {len(symbols)}")
    print(f"Shared tickers: {len(shared_symbols)}")
    print("Device: CPU")
    print(
        f"Yahoo: warmup={args.warmup_period}, latest={args.latest_period}, "
        f"interval={args.interval}, chunks={args.chunk_size}"
    )

    started = time.perf_counter()
    models = ModelBundle(
        artifacts_root=args.model_artifacts_root,
        torch_threads=args.torch_threads,
    )
    timings["model_loading_seconds"] = time.perf_counter() - started

    prediction_verification: dict[str, float] = {}
    if not args.skip_saved_prediction_check:
        started = time.perf_counter()
        prediction_verification = models.verify_saved_predictions(
            intraday_root=args.intraday_root,
            tolerance=args.prediction_tolerance,
        )
        timings["saved_prediction_check_seconds"] = time.perf_counter() - started
        print(
            "Saved prediction check: "
            + ", ".join(
                f"{pair} max_diff={difference:.3g}"
                for pair, difference in prediction_verification.items()
            )
        )

    provider = YahooFiveMinuteProvider(
        interval=args.interval,
        chunk_size=args.chunk_size,
        threads=args.yahoo_threads,
    )

    started = time.perf_counter()
    warmup = provider.download(
        requested_downloads,
        period=args.warmup_period,
        desc="Yahoo warmup",
    )
    timings["warmup_fetch_seconds"] = time.perf_counter() - started
    warm_history, warm_fallback = provider.split_newest(warmup.frames)

    started = time.perf_counter()
    states: dict[str, SymbolFeatureState] = {}
    state_errors: dict[str, str] = {}
    for symbol in tqdm(symbols, desc="Precompute states", unit="symbol", smoothing=0):
        history = warm_history.get(symbol)
        if history is None or history.empty:
            state_errors[symbol] = warmup.errors.get(symbol, "no warmup history")
            continue
        try:
            states[symbol] = SymbolFeatureState(
                symbol=symbol,
                sector=sector_map.get(symbol, "Unknown"),
                history=history,
                feature_columns=models.feature_columns,
            )
        except Exception as exc:
            state_errors[symbol] = f"{type(exc).__name__}: {exc}"

    try:
        shared_state = SharedMarketState(warm_history)
    except Exception as exc:
        raise RuntimeError(f"could not initialize shared market state: {exc}") from exc
    timings["state_precompute_seconds"] = time.perf_counter() - started

    started = time.perf_counter()
    latest = provider.download(
        requested_downloads,
        period=args.latest_period,
        desc="Yahoo latest",
    )
    timings["latest_fetch_seconds"] = time.perf_counter() - started

    started = time.perf_counter()
    latest_shared: dict[str, pd.DataFrame] = {}
    shared_fallback_used: list[str] = []
    for ticker in shared_symbols:
        frame = latest.frames.get(ticker)
        if frame is not None and not frame.empty:
            latest_shared[ticker] = frame
        elif ticker in warm_fallback:
            latest_shared[ticker] = one_row_frame(warm_fallback[ticker])
            shared_fallback_used.append(ticker)
    shared_state.add_latest(latest_shared)
    timings["shared_update_seconds"] = time.perf_counter() - started

    started = time.perf_counter()
    feature_rows: list[dict[str, float]] = []
    successful_symbols: list[str] = []
    candle_times: dict[str, str] = {}
    candles: dict[str, pd.Series] = {}
    fallback_symbols: list[str] = []
    catchup_counts: dict[str, int] = {}
    nonfinite_fills: dict[str, int] = {}

    for symbol in tqdm(
        sorted(states),
        desc="Finalize features",
        unit="symbol",
        smoothing=0,
    ):
        state = states[symbol]
        candle, used_fallback, catchup_rows = latest_candidate(
            state=state,
            downloaded=latest.frames.get(symbol),
            fallback=warm_fallback.get(symbol),
        )
        if candle is None:
            state_errors[symbol] = "no candle newer than precomputed history"
            continue
        try:
            shared_changes = shared_state.snapshot(pd.Timestamp(candle.name))
            row, fill_count = state.finalize(candle, shared_changes)
        except Exception as exc:
            state_errors[symbol] = f"{type(exc).__name__}: {exc}"
            continue

        if used_fallback:
            fallback_symbols.append(symbol)
        if catchup_rows:
            catchup_counts[symbol] = catchup_rows
        if fill_count:
            nonfinite_fills[symbol] = fill_count

        successful_symbols.append(symbol)
        feature_rows.append(row)
        candle_times[symbol] = pd.Timestamp(candle.name).isoformat()
        candles[symbol] = candle

    feature_frame = pd.DataFrame(feature_rows, index=successful_symbols)
    feature_frame = feature_frame.reindex(columns=models.feature_columns)
    timings["feature_finalization_seconds"] = time.perf_counter() - started

    if feature_frame.empty:
        raise RuntimeError("no live feature rows were finalized")
    feature_values = feature_frame.to_numpy(dtype=np.float64)
    if not np.isfinite(feature_values).all():
        raise ValueError("final live feature frame contains non-finite values")

    parity_summary: dict[str, object] = {
        "checked": 0,
        "maximum_absolute_difference": None,
        "failed_symbols": {},
    }
    if not args.skip_feature_parity:
        started = time.perf_counter()
        maximum_difference = 0.0
        failed_symbols: dict[str, dict[str, object]] = {}
        for symbol in tqdm(
            successful_symbols,
            desc="Reference parity",
            unit="symbol",
            smoothing=0,
        ):
            parity = states[symbol].compare_reference(
                candle=candles[symbol],
                shared_state=shared_state,
                tolerance=args.parity_tolerance,
            )
            maximum_difference = max(
                maximum_difference,
                parity.max_absolute_difference,
            )
            if parity.differing_columns:
                failed_symbols[symbol] = {
                    "max_absolute_difference": parity.max_absolute_difference,
                    "differing_columns": parity.differing_columns,
                }
        timings["feature_parity_check_seconds"] = time.perf_counter() - started
        parity_summary = {
            "checked": len(successful_symbols),
            "maximum_absolute_difference": maximum_difference,
            "failed_symbols": failed_symbols,
        }
        if failed_symbols:
            examples = list(failed_symbols.items())[:3]
            raise ValueError(f"incremental/reference feature parity failed: {examples}")
        print(
            f"Feature parity: {len(successful_symbols)} rows, "
            f"max_diff={maximum_difference:.3g}"
        )

    started = time.perf_counter()
    pair_results = models.predict(
        symbols=successful_symbols,
        feature_frame=feature_frame,
        batch_size=args.model_batch_size,
    )
    timings["inference_total_seconds"] = time.perf_counter() - started

    output_frames = []
    for result in pair_results:
        timings[
            f"{result.definition.name}_base_inference_seconds"
        ] = result.base_seconds
        timings[
            f"{result.definition.name}_meta_inference_seconds"
        ] = result.meta_seconds
        pair_frame = result.frame.copy()
        pair_frame.insert(
            2,
            "candle_time",
            pair_frame["symbol"].map(candle_times),
        )
        output_frames.append(pair_frame)
    results = pd.concat(output_frames, ignore_index=True)

    timings["steady_cycle_seconds"] = sum(
        timings[name]
        for name in (
            "latest_fetch_seconds",
            "shared_update_seconds",
            "feature_finalization_seconds",
            "inference_total_seconds",
        )
    )
    timings["cold_start_seconds"] = sum(
        timings[name]
        for name in (
            "model_loading_seconds",
            "warmup_fetch_seconds",
            "state_precompute_seconds",
            "steady_cycle_seconds",
        )
    )

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    predictions_path = args.output_dir / f"live_predictions_{run_id}.csv"
    timings_path = args.output_dir / f"timings_{run_id}.json"

    started = time.perf_counter()
    results.to_csv(predictions_path, index=False)
    report = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "symbols_requested": len(symbols),
        "symbols_with_state": len(states),
        "symbols_inferred": len(successful_symbols),
        "pairs": pair_definitions_json(),
        "timings": timings,
        "warmup_missing": warmup.missing,
        "latest_missing": latest.missing,
        "state_errors": state_errors,
        "fallback_symbols": fallback_symbols,
        "shared_fallback_tickers": shared_fallback_used,
        "catchup_rows": catchup_counts,
        "nonfinite_values_replaced_with_historical_zero_semantics": nonfinite_fills,
        "feature_parity": parity_summary,
        "saved_prediction_verification": prediction_verification,
        "predictions_path": str(predictions_path),
    }
    write_json(timings_path, report)
    timings["output_write_seconds"] = time.perf_counter() - started
    timings["benchmark_wall_seconds"] = time.perf_counter() - benchmark_started
    report["timings"] = timings
    write_json(timings_path, report)

    print()
    print("Data")
    print("-" * 84)
    print(f"requested symbols:          {len(symbols)}")
    print(f"precomputed states:         {len(states)}")
    print(f"inferred symbols:           {len(successful_symbols)}")
    print(f"warmup missing:             {len(warmup.missing)}")
    print(f"latest missing:             {len(latest.missing)}")
    print(f"fallback candles used:      {len(fallback_symbols)}")
    print(f"state/finalization errors:  {len(state_errors)}")
    print(f"non-finite zero fills:      {sum(nonfinite_fills.values())}")
    if state_errors:
        print("Errors:")
        for symbol, message in sorted(state_errors.items()):
            print(f"  {symbol}: {message}")

    print_timing_summary(timings)
    print_signal_summary(results)
    print()
    print(f"Predictions: {predictions_path}")
    print(f"Timing report: {timings_path}")
    return results, report


def main() -> None:
    args = parse_args()
    run_benchmark(args)


if __name__ == "__main__":
    main()
