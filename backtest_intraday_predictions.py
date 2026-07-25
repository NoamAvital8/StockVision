from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from build_massive_intraday_data import (
    DEFAULT_RATE_LIMIT_SLEEP_SECONDS,
    DEFAULT_REQUEST_PAUSE_SECONDS,
    download_massive_aggregates,
    get_api_key,
    prepare_ohlcv_data,
)
from train_mlp_general import build_split_masks, load_labeled_parquet


SYMBOLS = ["TSLA", "AAPL", "MSFT", "GOOG", "NVDA"]


@dataclass(frozen=True)
class Candidate:
    name: str
    kind: str
    pair_folder: str
    tp: float
    sl: float
    threshold: float
    predictions_path: Path
    labeled_path: Path
    lookback: int = 78


def candidate_configs() -> list[Candidate]:
    return [
        Candidate(
            name="MLP_0p75_0p35_t0p90",
            kind="mlp",
            pair_folder="tp_0p75_sl_0p35",
            tp=0.75,
            sl=0.35,
            threshold=0.90,
            predictions_path=Path("model_artifacts/intraday_5m_h3_mlp_general/intraday_data_tp_0p75_sl_0p35/test_predictions.parquet"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/intraday_data_tp_0p75_sl_0p35.parquet"),
        ),
        Candidate(
            name="MLP_1_0p5_t0p90",
            kind="mlp",
            pair_folder="tp_1_sl_0p5",
            tp=1.0,
            sl=0.5,
            threshold=0.90,
            predictions_path=Path("model_artifacts/intraday_5m_h3_mlp_general/intraday_data_tp_1_sl_0p5/test_predictions.parquet"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/intraday_data_tp_1_sl_0p5.parquet"),
        ),
        Candidate(
            name="MLP_1_0p5_t0p95",
            kind="mlp",
            pair_folder="tp_1_sl_0p5",
            tp=1.0,
            sl=0.5,
            threshold=0.95,
            predictions_path=Path("model_artifacts/intraday_5m_h3_mlp_general/intraday_data_tp_1_sl_0p5/test_predictions.parquet"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/intraday_data_tp_1_sl_0p5.parquet"),
        ),
        Candidate(
            name="LSTM_0p75_0p35_t0p90",
            kind="lstm",
            pair_folder="tp_0p75_sl_0p35",
            tp=0.75,
            sl=0.35,
            threshold=0.90,
            predictions_path=Path("model_artifacts/intraday_5m_h3_lstm_general/tp_0p75_sl_0p35/test_predictions.csv"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/labeled/tp_0p75_sl_0p35"),
        ),
        Candidate(
            name="LSTM_1_0p5_t0p90",
            kind="lstm",
            pair_folder="tp_1_sl_0p5",
            tp=1.0,
            sl=0.5,
            threshold=0.90,
            predictions_path=Path("model_artifacts/intraday_5m_h3_lstm_general/tp_1_sl_0p5/test_predictions.csv"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/labeled/tp_1_sl_0p5"),
        ),
        Candidate(
            name="LSTM_1_0p5_t0p95",
            kind="lstm",
            pair_folder="tp_1_sl_0p5",
            tp=1.0,
            sl=0.5,
            threshold=0.95,
            predictions_path=Path("model_artifacts/intraday_5m_h3_lstm_general/tp_1_sl_0p5/test_predictions.csv"),
            labeled_path=Path("intraday_data_5stocks_5m_h3/labeled/tp_1_sl_0p5"),
        ),
    ]


def clean_api_key_from_env() -> str | None:
    value = os.environ.get("MASSIVE_API_KEY")
    return value.strip().strip("\"'") if value else None


def load_predictions(candidate: Candidate) -> pd.DataFrame:
    if candidate.predictions_path.suffix == ".parquet":
        predictions = pd.read_parquet(candidate.predictions_path)
    else:
        predictions = pd.read_csv(candidate.predictions_path)

    predictions = predictions.copy()
    predictions["probability"] = pd.to_numeric(predictions["probability"], errors="coerce")
    predictions["label"] = pd.to_numeric(predictions["label"], errors="coerce").astype(int)

    if candidate.kind == "mlp":
        data = load_labeled_parquet(candidate.labeled_path)
        _, _, test_mask, _ = build_split_masks(data)
        meta = data.loc[test_mask, ["symbol", "date", "label"]].reset_index(drop=True)
        if len(meta) != len(predictions):
            raise ValueError(f"{candidate.name}: prediction rows do not match reconstructed MLP test rows")
        predictions["symbol"] = meta["symbol"].to_numpy()
        predictions["timestamp"] = meta["date"].dt.tz_convert(None).to_numpy()
        predictions["label"] = meta["label"].to_numpy(dtype=int)
        return predictions

    if candidate.kind == "lstm":
        rows = []
        for symbol in SYMBOLS:
            path = candidate.labeled_path / f"{symbol}.csv"
            data = pd.read_csv(path)
            timestamps = pd.to_datetime(data["date"], utc=True, errors="coerce").dt.tz_convert(None)
            labels = pd.to_numeric(data["label"], errors="coerce").astype(int)
            sequence_count = len(data) - candidate.lookback + 1
            train_count = int(sequence_count * 0.70)
            val_count = int(sequence_count * 0.15)
            for sequence_index in range(train_count + val_count, sequence_count):
                target_position = sequence_index + candidate.lookback - 1
                rows.append({
                    "symbol": symbol,
                    "timestamp": timestamps.iloc[target_position],
                    "label": int(labels.iloc[target_position]),
                })

        meta = pd.DataFrame(rows)
        if len(meta) != len(predictions):
            raise ValueError(f"{candidate.name}: prediction rows do not match reconstructed LSTM test rows")
        predictions["symbol"] = meta["symbol"].to_numpy()
        predictions["timestamp"] = meta["timestamp"].to_numpy()
        predictions["label"] = meta["label"].to_numpy(dtype=int)
        return predictions

    raise ValueError(f"unknown candidate kind: {candidate.kind}")


def cache_price_data(
    tickers: list[str],
    start: str,
    end: str,
    interval: str,
    cache_dir: Path,
    api_key: str,
    request_pause_seconds: float,
    rate_limit_sleep_seconds: float,
) -> dict[str, pd.DataFrame]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    prices = {}

    for ticker in tickers:
        cache_path = cache_dir / f"{ticker}_{interval}_{start}_{end}.csv".replace(":", "")
        if cache_path.exists():
            data = pd.read_csv(cache_path)
            data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True, errors="coerce").dt.tz_convert(None)
            data = data.dropna(subset=["timestamp"]).set_index("timestamp").sort_index()
            prices[ticker] = data
            continue

        raw = download_massive_aggregates(
            ticker=ticker,
            start=start,
            end=end,
            interval=interval,
            api_key=api_key,
            regular_hours_only=True,
            request_pause_seconds=request_pause_seconds,
            rate_limit_sleep_seconds=rate_limit_sleep_seconds,
        )
        data = prepare_ohlcv_data(raw)
        if data is None or data.empty:
            raise RuntimeError(f"no price data for {ticker}")

        out = data.reset_index().rename(columns={"index": "timestamp"})
        out.to_csv(cache_path, index=False)
        prices[ticker] = data

    return prices


def trade_outcome(
    prices: pd.DataFrame,
    timestamp: pd.Timestamp,
    tp: float,
    sl: float,
    horizon: int,
) -> dict | None:
    if timestamp not in prices.index:
        return None

    entry_position = prices.index.get_loc(timestamp)
    if isinstance(entry_position, slice) or not isinstance(entry_position, (int, np.integer)):
        return None
    if entry_position + horizon >= len(prices):
        return None

    entry_close = float(prices["Close"].iloc[entry_position])
    if not np.isfinite(entry_close) or entry_close <= 0:
        return None

    tp_price = entry_close * (1 + tp / 100)
    sl_price = entry_close * (1 - sl / 100)
    future = prices.iloc[entry_position + 1: entry_position + 1 + horizon]

    if len(future) < horizon:
        return None

    for future_timestamp, row in future.iterrows():
        hit_tp = float(row["High"]) >= tp_price
        hit_sl = float(row["Low"]) <= sl_price
        if hit_tp and hit_sl:
            return {
                "exit_timestamp": future_timestamp,
                "return_pct": -sl,
                "reason": "both_hit_sl_first",
            }
        if hit_sl:
            return {
                "exit_timestamp": future_timestamp,
                "return_pct": -sl,
                "reason": "sl",
            }
        if hit_tp:
            return {
                "exit_timestamp": future_timestamp,
                "return_pct": tp,
                "reason": "tp",
            }

    exit_row = future.iloc[-1]
    exit_timestamp = future.index[-1]
    return {
        "exit_timestamp": exit_timestamp,
        "return_pct": 100 * (float(exit_row["Close"]) / entry_close - 1),
        "reason": "expired",
    }


def build_candidate_trades(
    candidate: Candidate,
    prices: dict[str, pd.DataFrame],
    horizon: int,
) -> pd.DataFrame:
    predictions = load_predictions(candidate)
    signals = predictions[predictions["probability"] >= candidate.threshold].copy()
    rows = []

    for row in signals.itertuples(index=False):
        symbol = row.symbol
        timestamp = pd.Timestamp(row.timestamp)
        outcome = trade_outcome(prices[symbol], timestamp, candidate.tp, candidate.sl, horizon)
        if outcome is None:
            continue
        rows.append({
            "model": candidate.name,
            "symbol": symbol,
            "entry_timestamp": timestamp,
            "exit_timestamp": outcome["exit_timestamp"],
            "probability": float(row.probability),
            "label": int(row.label),
            "return_pct": float(outcome["return_pct"]),
            "reason": outcome["reason"],
        })

    return pd.DataFrame(rows).sort_values(["entry_timestamp", "probability"], ascending=[True, False])


def simulate_trades(
    candidate: Candidate,
    candidate_trades: pd.DataFrame,
    notional: float,
    max_open_trades: int,
    round_trip_fee: float,
    one_open_per_symbol: bool,
) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    open_trades: list[dict] = []
    accepted = []
    realized_pnl = 0.0
    equity_rows = []
    initial_capital = notional * max_open_trades

    grouped = candidate_trades.groupby("entry_timestamp", sort=True)
    for entry_timestamp, group in grouped:
        remaining = []
        for open_trade in open_trades:
            if open_trade["exit_timestamp"] <= entry_timestamp:
                realized_pnl += open_trade["net_pnl"]
                equity_rows.append({
                    "timestamp": open_trade["exit_timestamp"],
                    "realized_pnl": realized_pnl,
                    "equity": initial_capital + realized_pnl,
                })
            else:
                remaining.append(open_trade)
        open_trades = remaining

        for row in group.sort_values("probability", ascending=False).itertuples(index=False):
            if len(open_trades) >= max_open_trades:
                continue
            if one_open_per_symbol and any(trade["symbol"] == row.symbol for trade in open_trades):
                continue

            gross_pnl = notional * float(row.return_pct) / 100
            net_pnl = gross_pnl - round_trip_fee
            trade = {
                "model": candidate.name,
                "symbol": row.symbol,
                "entry_timestamp": row.entry_timestamp,
                "exit_timestamp": row.exit_timestamp,
                "probability": row.probability,
                "label": row.label,
                "return_pct": row.return_pct,
                "reason": row.reason,
                "gross_pnl": gross_pnl,
                "net_pnl": net_pnl,
            }
            open_trades.append(trade)
            accepted.append(trade)

    for open_trade in sorted(open_trades, key=lambda item: item["exit_timestamp"]):
        realized_pnl += open_trade["net_pnl"]
        equity_rows.append({
            "timestamp": open_trade["exit_timestamp"],
            "realized_pnl": realized_pnl,
            "equity": initial_capital + realized_pnl,
        })

    trades = pd.DataFrame(accepted)
    equity = pd.DataFrame(equity_rows).sort_values("timestamp") if equity_rows else pd.DataFrame()
    if not equity.empty:
        running_max = equity["equity"].cummax()
        drawdown = equity["equity"] / running_max - 1
        max_drawdown_pct = float(drawdown.min() * 100)
    else:
        max_drawdown_pct = 0.0

    if trades.empty:
        summary = {
            "model": candidate.name,
            "trades": 0,
            "wins": 0,
            "precision": 0.0,
            "gross_pnl": 0.0,
            "fees": 0.0,
            "net_pnl": 0.0,
            "return_on_10k_pct": 0.0,
            "max_drawdown_pct": 0.0,
        }
        return summary, trades, equity

    wins = int((trades["return_pct"] > 0).sum())
    summary = {
        "model": candidate.name,
        "threshold": candidate.threshold,
        "tp": candidate.tp,
        "sl": candidate.sl,
        "one_open_per_symbol": one_open_per_symbol,
        "candidate_signals": int(len(candidate_trades)),
        "trades": int(len(trades)),
        "wins": wins,
        "losses": int(len(trades) - wins),
        "precision": float(wins / len(trades)),
        "label_precision": float(trades["label"].mean()),
        "tp_exits": int((trades["reason"] == "tp").sum()),
        "sl_exits": int(trades["reason"].isin(["sl", "both_hit_sl_first"]).sum()),
        "expired_exits": int((trades["reason"] == "expired").sum()),
        "avg_return_pct_before_fee": float(trades["return_pct"].mean()),
        "gross_pnl": float(trades["gross_pnl"].sum()),
        "fees": float(round_trip_fee * len(trades)),
        "net_pnl": float(trades["net_pnl"].sum()),
        "return_on_10k_pct": float(trades["net_pnl"].sum() / initial_capital * 100),
        "max_drawdown_pct": max_drawdown_pct,
        "avg_concurrent_estimate": float(
            len(trades) * horizon_minutes(candidate_trades) / max(
                1.0,
                (candidate_trades["entry_timestamp"].max() - candidate_trades["entry_timestamp"].min()).total_seconds() / 60,
            )
        ) if len(candidate_trades) else 0.0,
    }
    return summary, trades, equity


def horizon_minutes(candidate_trades: pd.DataFrame) -> float:
    if candidate_trades.empty:
        return 0.0
    durations = (
        pd.to_datetime(candidate_trades["exit_timestamp"]) - pd.to_datetime(candidate_trades["entry_timestamp"])
    ).dt.total_seconds() / 60
    return float(durations.clip(lower=0).mean())


def buy_and_hold_summary(
    ticker: str,
    prices: pd.DataFrame,
    start_timestamp: pd.Timestamp,
    end_timestamp: pd.Timestamp,
    capital: float,
    round_trip_fee: float,
) -> dict:
    start_position = prices.index.searchsorted(start_timestamp, side="left")
    end_position = prices.index.searchsorted(end_timestamp, side="right") - 1
    if start_position < 0 or start_position >= len(prices) or end_position < 0:
        raise ValueError(f"cannot align buy-and-hold window for {ticker}")

    buy_close = float(prices["Close"].iloc[start_position])
    sell_close = float(prices["Close"].iloc[end_position])
    gross_return_pct = 100 * (sell_close / buy_close - 1)
    gross_pnl = capital * gross_return_pct / 100
    net_pnl = gross_pnl - round_trip_fee
    return {
        "benchmark": ticker,
        "start": str(prices.index[start_position]),
        "end": str(prices.index[end_position]),
        "gross_return_pct": gross_return_pct,
        "gross_pnl": gross_pnl,
        "fees": round_trip_fee,
        "net_pnl": net_pnl,
        "return_on_10k_pct": net_pnl / capital * 100,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest saved intraday model predictions against Massive OHLC.")
    parser.add_argument("--output-dir", default="model_artifacts/intraday_5m_h3_backtest")
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--horizon", type=int, default=3)
    parser.add_argument("--notional", type=float, default=1000.0)
    parser.add_argument("--max-open-trades", type=int, default=10)
    parser.add_argument("--fee-per-execution", type=float, default=1.5)
    parser.add_argument("--api-key-env", default="MASSIVE_API_KEY")
    parser.add_argument("--request-pause-seconds", type=float, default=DEFAULT_REQUEST_PAUSE_SECONDS)
    parser.add_argument("--rate-limit-sleep-seconds", type=float, default=DEFAULT_RATE_LIMIT_SLEEP_SECONDS)
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    candidates = candidate_configs()
    all_predictions = [load_predictions(candidate) for candidate in candidates]
    combined_meta = pd.concat([
        predictions[["symbol", "timestamp"]]
        for predictions in all_predictions
    ], ignore_index=True)
    start_timestamp = pd.to_datetime(combined_meta["timestamp"]).min()
    end_timestamp = pd.to_datetime(combined_meta["timestamp"]).max() + pd.Timedelta(days=7)
    start = start_timestamp.date().isoformat()
    end = end_timestamp.date().isoformat()

    api_key = get_api_key(api_key=clean_api_key_from_env(), env_name=args.api_key_env)
    tickers = sorted(set(SYMBOLS + ["SPY", "QQQ"]))
    prices = cache_price_data(
        tickers=tickers,
        start=start,
        end=end,
        interval=args.interval,
        cache_dir=output_dir / "price_cache",
        api_key=api_key,
        request_pause_seconds=args.request_pause_seconds,
        rate_limit_sleep_seconds=args.rate_limit_sleep_seconds,
    )

    round_trip_fee = args.fee_per_execution * 2
    summaries = []
    for candidate in candidates:
        candidate_trades = build_candidate_trades(candidate, prices, args.horizon)
        candidate_trades.to_csv(output_dir / f"{candidate.name}_candidate_signals.csv", index=False)
        for one_open_per_symbol in [False, True]:
            summary, trades, equity = simulate_trades(
                candidate=candidate,
                candidate_trades=candidate_trades,
                notional=args.notional,
                max_open_trades=args.max_open_trades,
                round_trip_fee=round_trip_fee,
                one_open_per_symbol=one_open_per_symbol,
            )
            mode = "one_per_symbol" if one_open_per_symbol else "max10_any_symbol"
            summary["mode"] = mode
            trades.to_csv(output_dir / f"{candidate.name}_{mode}_trades.csv", index=False)
            equity.to_csv(output_dir / f"{candidate.name}_{mode}_equity.csv", index=False)
            summaries.append(summary)

    summary_frame = pd.DataFrame(summaries)
    summary_frame.to_csv(output_dir / "strategy_summary.csv", index=False)

    benchmark_start = pd.to_datetime(combined_meta["timestamp"]).min()
    benchmark_end = pd.to_datetime(combined_meta["timestamp"]).max()
    capital = args.notional * args.max_open_trades
    benchmarks = pd.DataFrame([
        buy_and_hold_summary("SPY", prices["SPY"], benchmark_start, benchmark_end, capital, round_trip_fee),
        buy_and_hold_summary("QQQ", prices["QQQ"], benchmark_start, benchmark_end, capital, round_trip_fee),
    ])
    benchmarks.to_csv(output_dir / "benchmark_summary.csv", index=False)

    with open(output_dir / "metadata.json", "w", encoding="utf-8") as file:
        json.dump({
            "interval": args.interval,
            "horizon": args.horizon,
            "notional": args.notional,
            "max_open_trades": args.max_open_trades,
            "fee_per_execution": args.fee_per_execution,
            "round_trip_fee": round_trip_fee,
            "start": start,
            "end": end,
            "benchmark_start": str(benchmark_start),
            "benchmark_end": str(benchmark_end),
        }, file, indent=2)

    print("STRATEGIES")
    columns = [
        "model",
        "mode",
        "trades",
        "precision",
        "label_precision",
        "tp_exits",
        "sl_exits",
        "expired_exits",
        "avg_return_pct_before_fee",
        "gross_pnl",
        "fees",
        "net_pnl",
        "return_on_10k_pct",
        "max_drawdown_pct",
    ]
    print(summary_frame[columns].to_string(index=False, float_format=lambda value: f"{value:.4f}"))
    print()
    print("BENCHMARKS")
    print(benchmarks.to_string(index=False, float_format=lambda value: f"{value:.4f}"))
    print()
    print(f"Saved outputs to {output_dir}")


if __name__ == "__main__":
    main()
