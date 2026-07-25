import argparse
import json
import math
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import pandas_market_calendars as mcal
import yfinance as yf
from tqdm import tqdm

import stock_features as sf


PERIODS = [20, 50, 150]
DEFAULT_MIN_HISTORY_ROWS = 750

MARKET_PCT_CHANGES = None
MARKET_DATES = None
CRYPTO_FEAR_GREED = None
CRYPTO_DATES = None
NEXT_MARKET_DAY_CACHE = {}


def normalize_date(value) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert("UTC").tz_localize(None)
    return timestamp.normalize()


def prepare_market_data(market_pct_changes: pd.DataFrame | None) -> tuple[pd.DataFrame | None, pd.Index | None]:
    if market_pct_changes is None or market_pct_changes.empty:
        return None, None

    market = market_pct_changes.copy()
    market.index = pd.to_datetime(market.index, utc=True).tz_convert(None).normalize()
    market = market.groupby(level=0).last().sort_index()
    return market, market.index


def prepare_crypto_data(crypto_fear_greed: pd.DataFrame | None) -> tuple[pd.Series | None, pd.Index | None]:
    if crypto_fear_greed is None or crypto_fear_greed.empty or "timestamp" not in crypto_fear_greed:
        return None, None

    crypto = crypto_fear_greed.copy()
    crypto["date"] = pd.to_datetime(crypto["timestamp"], utc=True).dt.tz_convert(None).dt.normalize()
    crypto = crypto.sort_values("date").drop_duplicates("date", keep="last")
    crypto = crypto.set_index("date")["value"].astype(float)
    return crypto, crypto.index


def init_worker(market_pct_changes: pd.DataFrame | None, crypto_fear_greed: pd.DataFrame | None) -> None:
    global MARKET_PCT_CHANGES
    global MARKET_DATES
    global CRYPTO_FEAR_GREED
    global CRYPTO_DATES
    global NEXT_MARKET_DAY_CACHE

    MARKET_PCT_CHANGES, MARKET_DATES = prepare_market_data(market_pct_changes)
    CRYPTO_FEAR_GREED, CRYPTO_DATES = prepare_crypto_data(crypto_fear_greed)
    NEXT_MARKET_DAY_CACHE = {}


def download_stock_data(tickers: list[str], period: str) -> pd.DataFrame | None:
    try:
        data = yf.download(
            tickers,
            period=period,
            auto_adjust=True,
            interval="1d",
            actions=True,
            progress=True,
            multi_level_index=False,
            group_by="ticker",
            threads=True,
        )
        if data is not None and not data.empty and data.index.tz is None:
            data.index = data.index.tz_localize("UTC")
        return data
    except Exception as exc:
        print(f"Error downloading stock data: {exc}")
        return None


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


def pct_distance(current_value, reference_value) -> float:
    if reference_value is None or pd.isna(reference_value) or reference_value == 0:
        return math.nan
    return 100 * (current_value / reference_value - 1)


def get_market_change_for_date(row_date) -> dict:
    if MARKET_PCT_CHANGES is None or MARKET_DATES is None or len(MARKET_DATES) == 0:
        return {}

    date = normalize_date(row_date)
    positions = MARKET_DATES <= date
    if not positions.any():
        return {}

    matched_date = MARKET_DATES[positions][-1]
    return MARKET_PCT_CHANGES.loc[matched_date].to_dict()


def get_crypto_fear_greed_for_date(row_date) -> float:
    if CRYPTO_FEAR_GREED is None or CRYPTO_DATES is None or len(CRYPTO_DATES) == 0:
        return math.nan

    date = normalize_date(row_date)
    positions = CRYPTO_DATES <= date
    if not positions.any():
        return math.nan

    matched_date = CRYPTO_DATES[positions][-1]
    return float(CRYPTO_FEAR_GREED.loc[matched_date])


def get_next_market_day_one_hot_cached(data: pd.DataFrame) -> list[int]:
    last_date = pd.Timestamp(data.index[-1]).date()
    if last_date not in NEXT_MARKET_DAY_CACHE:
        NEXT_MARKET_DAY_CACHE[last_date] = sf.next_market_day_one_hot(data)
    return NEXT_MARKET_DAY_CACHE[last_date]


def build_market_day_index(data_index, earnings_dates: pd.DatetimeIndex, market: str = "NYSE") -> pd.DatetimeIndex:
    market_dates = pd.to_datetime(data_index, utc=True, errors="coerce")
    market_dates = pd.DatetimeIndex(market_dates).dropna().normalize()

    if len(market_dates) == 0:
        return market_dates

    last_market_date = market_dates.max()
    max_earnings_date = earnings_dates.max() if len(earnings_dates) > 0 else last_market_date

    if pd.notna(max_earnings_date) and max_earnings_date > last_market_date:
        calendar = mcal.get_calendar(market)
        schedule = calendar.schedule(
            start_date=(last_market_date + pd.Timedelta(days=1)).date(),
            end_date=max_earnings_date.date(),
        )
        future_dates = pd.to_datetime(schedule.index, utc=True, errors="coerce").normalize()
        market_dates = market_dates.union(pd.DatetimeIndex(future_dates))

    return pd.DatetimeIndex(sorted(market_dates.unique()))


def serialize_for_csv(value):
    if isinstance(value, (list, tuple)):
        return json.dumps(value)

    if isinstance(value, np.ndarray):
        return json.dumps(value.tolist())

    if isinstance(value, (np.bool_, bool)):
        return int(value)

    if isinstance(value, (np.integer,)):
        return int(value)

    if isinstance(value, (np.floating,)):
        return float(value)

    if isinstance(value, pd.Timestamp):
        return value.isoformat()

    return value


def build_row(
    symbol: str,
    data: pd.DataFrame,
    earnings_dates: pd.DatetimeIndex,
    market_dates: pd.DatetimeIndex,
    earnings_max_days: int | None,
) -> dict:
    row_date = data.index[-1]
    latest_close = data["Close"].iloc[-1]

    gap = sf.calculate_gap_n_days(data_df=data)
    performance_5 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=5)
    performance_25 = sf.calculate_performance_last_n_business_days(data_df=data, num_of_days=25)
    atr = sf.calculate_atr_pct(data)

    smas = {}
    smas_change = {}
    emas = {}
    emas_change = {}
    michos = {}
    for period in PERIODS:
        smas[period] = sf.calculate_sma(data, period)
        smas_change[period] = sf.calculate_sma_change(data, period)
        emas[period] = sf.calculate_ema(data, period)
        emas_change[period] = sf.calculate_ema_change(data, period)
        michos[period] = sf.micho_method(data, ma_value=period, atr=atr)

    ohlc_pct_changes = sf.get_last_k_days_ohlc_pct(data)
    candle_state = sf.last_candle_state(data)
    fib = sf.fibonacci_state(data, atr_percentage=atr)
    rsi = sf.calculate_rsi(data, return_all_data=False)
    cci = sf.calculate_cci(data, return_all_data=False)
    strong_line = sf.strong_line(data)
    double_bottom, _, _, _ = sf.double_bottom(data, atr_pct=atr)
    golden_cross = sf.is_golden_cross(data)
    losing_momentum = sf.losing_momentum(data)
    rhns_status, _ = sf.reversal_head_and_shoulders(data, atr_percentage=atr)
    week_day = sf.get_week_day_one_hot(data)
    month_day = get_next_market_day_one_hot_cached(data)
    earnings_report_days = sf.get_earnings_report_days(
        symbol,
        data=data,
        earnings_dates=earnings_dates,
        max_days=earnings_max_days,
    )
    earnings_report_market_days = sf.get_earnings_report_market_days(
        symbol,
        data=data,
        earnings_dates=earnings_dates,
        market_dates=market_dates,
        max_days=earnings_max_days,
    )

    row = {
        "symbol": symbol,
        "date": row_date,
        "gap": gap,
        "sma_50_over_sma_150": smas[50] > smas[150],
        "performance_5": performance_5,
        "performance_25": performance_25,
        "atr": atr,
        "rsi": rsi,
        "rsi_over_70": rsi > 70,
        "rsi_under_30": rsi < 30,
        "cci": cci,
        "cci_over_100": cci > 100,
        "cci_under_minus_100": cci < -100,
        "strong_line_count": strong_line["strong_line_count"],
        "strong_line_closed_above_line": strong_line["strong_line_closed_above_line"],
        "crypto_fear_and_greed": get_crypto_fear_greed_for_date(row_date),
        "days_until_next_report": earnings_report_days["days_until_next_report"],
        "days_since_last_report": earnings_report_days["days_since_last_report"],
        "market_days_until_next_report": earnings_report_market_days["market_days_until_next_report"],
        "market_days_since_last_report": earnings_report_market_days["market_days_since_last_report"],
        "double_bottom": double_bottom,
        "golden_cross": golden_cross,
        "losing_momentum": losing_momentum,
        "reversal_head_and_shoulders": rhns_status[0],
        "week_day": week_day,
        "month_day": month_day,
    }

    for period in PERIODS:
        row[f"sma_{period}"] = pct_distance(latest_close, smas[period])
        row[f"sma_{period}_change"] = smas_change[period]
        row[f"ema_{period}"] = pct_distance(latest_close, emas[period])
        row[f"ema_{period}_change"] = emas_change[period]
        row[f"micho_{period}"] = michos[period]

    if ohlc_pct_changes is not None:
        for col, days_dict in ohlc_pct_changes.items():
            for days_ago, value in days_dict.items():
                row[f"{col.lower()}_{days_ago}_days_ago_pct"] = value

    row = row | get_market_change_for_date(row_date) | candle_state | fib
    return {key: serialize_for_csv(value) for key, value in row.items()}


def process_symbol(
    symbol: str,
    data: pd.DataFrame,
    output_dir: str,
    years: int,
    min_years: int,
    min_history_rows: int,
    earnings_limit: int,
    earnings_max_days: int | None,
    skip_existing: bool,
) -> dict:
    output_path = Path(output_dir) / f"{symbol}.csv"
    if skip_existing and output_path.exists():
        return {
            "symbol": symbol,
            "status": "skipped_existing",
            "rows": 0,
            "path": str(output_path),
            "message": "output already exists",
        }

    if data is None or data.empty:
        return {"symbol": symbol, "status": "skipped", "rows": 0, "message": "missing data"}

    data = data.copy()
    data = data.sort_index()
    data = data.dropna(subset=["Open", "High", "Low", "Close"])

    if data.empty:
        return {"symbol": symbol, "status": "skipped", "rows": 0, "message": "empty OHLC data"}

    first_date = normalize_date(data.index[0])
    last_date = normalize_date(data.index[-1])
    min_required_start = last_date - pd.DateOffset(years=min_years)

    if first_date > min_required_start:
        return {
            "symbol": symbol,
            "status": "skipped",
            "rows": 0,
            "message": f"less than {min_years} years of data",
        }

    output_start_date = last_date - pd.DateOffset(years=years)
    output_positions = [
        index
        for index, date in enumerate(data.index)
        if normalize_date(date) >= output_start_date and index + 1 >= min_history_rows
    ]

    try:
        earnings_dates = sf.load_earnings_report_dates(
            symbol,
            limit=earnings_limit,
            raise_on_error=True,
        )
    except RuntimeError as exc:
        return {
            "symbol": symbol,
            "status": "skipped_earnings_error",
            "rows": 0,
            "message": str(exc),
        }

    market_dates = build_market_day_index(data.index, earnings_dates)

    rows = []
    for index in output_positions:
        historical_data = data.iloc[: index + 1]
        try:
            rows.append(build_row(symbol, historical_data, earnings_dates, market_dates, earnings_max_days))
        except Exception as exc:
            return {
                "symbol": symbol,
                "status": "failed",
                "rows": len(rows),
                "message": f"{type(exc).__name__}: {exc}",
            }

    if not rows:
        return {
            "symbol": symbol,
            "status": "skipped",
            "rows": 0,
            "message": "no rows after date/min-history filters",
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(output_path, index=False)

    return {
        "symbol": symbol,
        "status": "done",
        "rows": len(rows),
        "path": str(output_path),
        "message": "",
    }


def load_symbols_from_args(args) -> list[str]:
    if args.symbols:
        symbols = args.symbols
    else:
        symbols = sf.load_symbols()

    symbols = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
    if args.limit > 0:
        symbols = symbols[: args.limit]
    return symbols


def print_summary(results: list[dict]) -> None:
    status_counts = {}
    for result in results:
        status_counts[result["status"]] = status_counts.get(result["status"], 0) + 1

    print()
    print("Summary")
    print("-" * 72)
    for status, count in sorted(status_counts.items()):
        print(f"{status:18} {count}")

    print()
    print("Results")
    print("-" * 72)
    for result in results:
        symbol = result["symbol"]
        status = result["status"]
        rows = result["rows"]
        message = result.get("message", "")
        path = result.get("path", "")
        detail = path or message
        print(f"{symbol:8} {status:18} rows={rows:<6} {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build historical per-symbol feature CSVs in parallel."
    )
    parser.add_argument("--symbols", nargs="*", help="Optional symbols to run, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--limit", type=int, default=0, help="Limit symbols from stocks.txt. 0 means no limit.")
    parser.add_argument("--workers", type=int, default=max(1, min((os.cpu_count() or 2) - 1, 6)))
    parser.add_argument("--years", type=int, default=7, help="Number of recent years to output.")
    parser.add_argument("--min-years", type=int, default=5, help="Skip symbols with less history than this.")
    parser.add_argument("--min-history-rows", type=int, default=DEFAULT_MIN_HISTORY_ROWS)
    parser.add_argument("--earnings-limit", type=int, default=80, help="Earnings dates to request per symbol.")
    parser.add_argument(
        "--earnings-max-days",
        type=int,
        default=100,
        help="Cap earnings day features and use this value when unknown. Use -1 for NaN/no cap.",
    )
    parser.add_argument("--download-period", default="10y", help="yfinance period to download, e.g. 10y or max.")
    parser.add_argument("--output-dir", default="data", help="Folder for {symbol}.csv files.")
    parser.add_argument("--skip-existing", action="store_true", help="Skip symbols with existing CSV files.")
    args = parser.parse_args()

    symbols = load_symbols_from_args(args)
    if not symbols:
        print("No symbols to process.")
        return

    print(f"Symbols: {len(symbols)}")
    print(f"Workers: {args.workers}")
    print(f"Output: {Path(args.output_dir).resolve()}")
    print(f"Downloading stock data with period={args.download_period}")
    earnings_max_days = None if args.earnings_max_days < 0 else args.earnings_max_days

    downloaded_data = download_stock_data(symbols, period=args.download_period)
    if downloaded_data is None or downloaded_data.empty:
        print("No downloaded stock data. Stopping.")
        return

    print("Loading shared market and crypto data")
    market_pct_changes = sf.load_market_pct_changes(period=args.download_period, return_all_data=True)
    crypto_fear_greed = sf.load_crypto_fear_greed(0)

    Path(args.output_dir).mkdir(parents=True, exist_ok=True)

    tasks = []
    for symbol in symbols:
        data = extract_symbol_data(downloaded_data, symbol)
        tasks.append((symbol, data))

    results = []
    with ProcessPoolExecutor(
        max_workers=args.workers,
        initializer=init_worker,
        initargs=(market_pct_changes, crypto_fear_greed),
    ) as executor:
        future_to_symbol = {
            executor.submit(
                process_symbol,
                symbol,
                data,
                args.output_dir,
                args.years,
                args.min_years,
                args.min_history_rows,
                args.earnings_limit,
                earnings_max_days,
                args.skip_existing,
            ): symbol
            for symbol, data in tasks
        }

        with tqdm(total=len(future_to_symbol), desc="symbols", unit="symbol") as progress:
            for future in as_completed(future_to_symbol):
                symbol = future_to_symbol[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "symbol": symbol,
                        "status": "failed",
                        "rows": 0,
                        "message": f"{type(exc).__name__}: {exc}",
                    }

                results.append(result)
                progress.set_postfix_str(f"{result['symbol']} {result['status']} rows={result['rows']}")
                progress.update(1)

    results.sort(key=lambda item: item["symbol"])
    print_summary(results)


if __name__ == "__main__":
    main()
