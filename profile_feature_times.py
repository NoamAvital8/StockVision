import argparse
import functools
import math
import time
import warnings
from dataclasses import dataclass

import pandas as pd

import stock_features as sf


warnings.filterwarnings(
    "ignore",
    category=FutureWarning,
    message=r".*DataFrame\.pct_change.*",
)


PROFILED_FUNCTIONS = [
    "get_stock_data",
    "calculate_gap_n_days",
    "calculate_performance_last_n_business_days",
    "calculate_atr_pct",
    "calculate_sma",
    "calculate_sma_change",
    "calculate_ema",
    "calculate_ema_change",
    "micho_method",
    "get_last_k_days_ohlc_pct",
    "load_market_pct_changes",
    "last_candle_state",
    "fibonacci_state",
    "calculate_rsi",
    "calculate_cci",
    "strong_line",
    "load_crypto_fear_greed",
    "double_bottom",
    "is_golden_cross",
    "losing_momentum",
    "reversal_head_and_shoulders",
    "get_week_day_one_hot",
    "next_market_day_one_hot",
    # Internal helpers: useful for spotting repeated expensive work.
    "get_williams_fractals",
    "is_last_candle_green",
    "is_engulfing_candle",
    "is_last_candle_full",
    "is_down_trend",
    "is_up_trend",
    "is_inverted_hammer",
    "tweezer_bottom",
    "three_white_soldiers",
    "rising_three_methods",
    "reversal_head_and_shoulders_3_fractals",
    "reversal_head_and_shoulders_2_fractals",
    "calculate_bullish_fibonacci_levels",
]


@dataclass
class TimingStat:
    calls: int = 0
    total_seconds: float = 0.0
    max_seconds: float = 0.0
    errors: int = 0

    @property
    def avg_seconds(self) -> float:
        if self.calls == 0:
            return 0.0
        return self.total_seconds / self.calls


STATS = {}
ORIGINALS = {}


def record_time(name: str, elapsed_seconds: float, had_error: bool = False) -> None:
    stat = STATS.setdefault(name, TimingStat())
    stat.calls += 1
    stat.total_seconds += elapsed_seconds
    stat.max_seconds = max(stat.max_seconds, elapsed_seconds)
    if had_error:
        stat.errors += 1


def install_timers() -> None:
    for name in PROFILED_FUNCTIONS:
        func = getattr(sf, name, None)
        if not callable(func):
            continue

        ORIGINALS[name] = func

        @functools.wraps(func)
        def timed_function(*args, __func=func, __name=name, **kwargs):
            start = time.perf_counter()
            had_error = False
            try:
                return __func(*args, **kwargs)
            except Exception:
                had_error = True
                raise
            finally:
                record_time(__name, time.perf_counter() - start, had_error)

        setattr(sf, name, timed_function)


def load_symbols(limit: int) -> list[str]:
    symbols = sf.load_symbols()
    if limit > 0:
        return symbols[:limit]
    return symbols


def extract_symbol_data(downloaded_data, symbol: str) -> pd.DataFrame | None:
    if downloaded_data is None:
        return None

    required_cols = {"Open", "High", "Low", "Close"}

    direct = downloaded_data.get(symbol) if hasattr(downloaded_data, "get") else None
    if isinstance(direct, pd.DataFrame):
        direct = direct.dropna(how="all")
        if required_cols.issubset(direct.columns):
            return direct

    if isinstance(downloaded_data, pd.DataFrame):
        if required_cols.issubset(downloaded_data.columns):
            return downloaded_data.dropna(how="all")

        if isinstance(downloaded_data.columns, pd.MultiIndex):
            columns = downloaded_data.columns

            if symbol in columns.get_level_values(0):
                data = downloaded_data.xs(symbol, axis=1, level=0, drop_level=True)
                data = data.dropna(how="all")
                if required_cols.issubset(data.columns):
                    return data

            last_level = columns.nlevels - 1
            if symbol in columns.get_level_values(last_level):
                data = downloaded_data.xs(symbol, axis=1, level=last_level, drop_level=True)
                data = data.dropna(how="all")
                if required_cols.issubset(data.columns):
                    return data

    return None


def pct_distance(current_value, reference_value):
    if reference_value is None or pd.isna(reference_value) or reference_value == 0:
        return math.nan
    return 100 * (current_value / reference_value - 1)


def latest_crypto_value(crypto_fear_and_greed):
    if isinstance(crypto_fear_and_greed, pd.DataFrame):
        if crypto_fear_and_greed.empty or "value" not in crypto_fear_and_greed:
            return math.nan
        return float(crypto_fear_and_greed["value"].iloc[0])
    return crypto_fear_and_greed


def build_profiled_row(symbol: str, data: pd.DataFrame, periods: list[int], shared_data_mode: str, shared_data: dict):
    gap = sf.calculate_gap_n_days(data_df=data)
    performance_5 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=5)
    performance_25 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=25)
    atr = sf.calculate_atr_pct(data)

    smas = {}
    smas_change = {}
    emas = {}
    emas_change = {}
    michos = {}
    for period in periods:
        smas[period] = sf.calculate_sma(data, period)
        smas_change[period] = sf.calculate_sma_change(data, period)
        emas[period] = sf.calculate_ema(data, period)
        emas_change[period] = sf.calculate_ema_change(data, period)
        michos[period] = sf.micho_method(data, ma_value=period,atr=atr)

    ohlc_pct_changes = sf.get_last_k_days_ohlc_pct(data)

    if shared_data_mode == "cached":
        market_change = shared_data["market_change"]
        crypto_fear_and_greed = shared_data["crypto_fear_and_greed"]
    else:
        market_change = sf.load_market_pct_changes(return_all_data=False)
        crypto_fear_and_greed = sf.load_crypto_fear_greed(1)

    candle_state = sf.last_candle_state(data)
    fib = sf.fibonacci_state(data,atr_percentage=atr)
    rsi = sf.calculate_rsi(data, return_all_data=False)
    cci = sf.calculate_cci(data, return_all_data=False)
    strong_line = sf.strong_line(data)
    double_bottom, _, _, _ = sf.double_bottom(data,atr_pct=atr)
    golden_cross = sf.is_golden_cross(data)
    losing_momentum = sf.losing_momentum(data)
    rhns_status, _ = sf.reversal_head_and_shoulders(data,atr_percentage=atr)
    week_day = sf.get_week_day_one_hot(data)

    if shared_data_mode == "cached":
        next_market_day_cache = shared_data.setdefault("next_market_day_by_last_date", {})
        last_date = pd.Timestamp(data.index[-1]).date()
        if last_date not in next_market_day_cache:
            next_market_day_cache[last_date] = sf.next_market_day_one_hot(data)
        month_day = next_market_day_cache[last_date]
    else:
        month_day = sf.next_market_day_one_hot(data)

    latest_close = data["Close"].iloc[-1]
    row = {
        "symbol": symbol,
        "date": data.index[-1],
        "gap": gap,
        "performance_5": performance_5,
        "performance_25": performance_25,
        "sma_50_over_sma_150": smas[50] > smas[150],
        "atr": atr,
        "rsi": rsi,
        "rsi_over_70": rsi > 70,
        "rsi_under_30": rsi < 30,
        "cci": cci,
        "strong_line_count": strong_line["strong_line_count"],
        "strong_line_closed_above_line": strong_line["strong_line_closed_above_line"],
        "crypto_fear_and_greed": latest_crypto_value(crypto_fear_and_greed),
        "double_bottom": double_bottom,
        "golden_cross": golden_cross,
        "losing_momentum": losing_momentum,
        "reversal_head_and_shoulders": rhns_status[0],
        "week_day": week_day,
        "month_day": month_day,
    }

    for period in periods:
        row[f"sma_{period}"] = pct_distance(latest_close, smas[period])
        row[f"sma_{period}_change"] = smas_change[period]
        row[f"ema_{period}"] = pct_distance(latest_close, emas[period])
        row[f"ema_{period}_change"] = emas_change[period]
        row[f"micho_{period}"] = michos[period]

    if ohlc_pct_changes is not None:
        for col, days_dict in ohlc_pct_changes.items():
            for days_ago, value in days_dict.items():
                row[f"{col.lower()}_{days_ago}_days_ago_pct"] = value

    row = row | (market_change or {}) | candle_state | fib
    return row


def print_timing_report(success_count: int, failures: list[tuple[str, str, str]]) -> None:
    print()
    print("Timing report, sorted by total time")
    print("-" * 96)
    print(f"{'function':42} {'calls':>8} {'total_s':>10} {'avg_ms':>10} {'max_ms':>10} {'errors':>8}")
    print("-" * 96)

    for name, stat in sorted(STATS.items(), key=lambda item: item[1].total_seconds, reverse=True):
        print(
            f"{name:42} "
            f"{stat.calls:8d} "
            f"{stat.total_seconds:10.3f} "
            f"{stat.avg_seconds * 1000:10.2f} "
            f"{stat.max_seconds * 1000:10.2f} "
            f"{stat.errors:8d}"
        )

    repeated = [
        (name, stat)
        for name, stat in STATS.items()
        if success_count > 0 and stat.calls > success_count
    ]

    if repeated:
        print()
        print("Repeated-call suspects")
        print("-" * 96)
        for name, stat in sorted(repeated, key=lambda item: item[1].calls, reverse=True):
            calls_per_row = stat.calls / success_count
            print(f"{name:42} {stat.calls:8d} calls  {calls_per_row:8.2f} calls/successful row")

    if failures:
        print()
        print("Failures")
        print("-" * 96)
        for symbol, error_type, message in failures[:20]:
            print(f"{symbol:8} {error_type}: {message}")
        if len(failures) > 20:
            print(f"... and {len(failures) - 20} more")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Profile stock feature row-building time without changing project files."
    )
    parser.add_argument("--limit", type=int, default=100, help="Number of symbols from stocks.txt to profile.")
    parser.add_argument(
        "--shared-data",
        choices=["cached", "current"],
        default="cached",
        help=(
            "cached loads market/crypto data once; current mimics main.py and loads them "
            "inside each symbol loop."
        ),
    )
    args = parser.parse_args()

    periods = [20, 50, 150]
    install_timers()

    symbols = load_symbols(args.limit)
    print(f"Profiling {len(symbols)} symbols: {symbols[:5]}{'...' if len(symbols) > 5 else ''}")
    print(f"Shared data mode: {args.shared_data}")

    downloaded_data = sf.get_stock_data(symbols)

    shared_data = {}
    if args.shared_data == "cached":
        shared_data["market_change"] = sf.load_market_pct_changes(return_all_data=False) or {}
        shared_data["crypto_fear_and_greed"] = sf.load_crypto_fear_greed(1)

    rows_built = 0
    failures = []

    for symbol in symbols:
        data = extract_symbol_data(downloaded_data, symbol)
        if data is None or data.empty:
            failures.append((symbol, "MissingData", "Could not extract OHLC data for symbol."))
            continue

        start = time.perf_counter()
        try:
            build_profiled_row(symbol, data, periods, args.shared_data, shared_data)
            rows_built += 1
        except Exception as exc:
            failures.append((symbol, type(exc).__name__, str(exc)))
        finally:
            record_time("build_one_row_total", time.perf_counter() - start)

    print()
    print(f"Rows built successfully: {rows_built}/{len(symbols)}")
    print_timing_report(rows_built, failures)


if __name__ == "__main__":
    main()
