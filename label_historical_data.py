from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
import yfinance as yf
from tqdm import tqdm


PRICE_COLUMNS = ["High", "Low", "Close"]


def sanitize_percent(value: float) -> str:
    text = f"{float(value):g}"
    return text.replace("-", "m").replace(".", "p")


def pair_folder_name(tp: float, sl: float) -> str:
    return f"tp_{sanitize_percent(tp)}_sl_{sanitize_percent(sl)}"


def validate_tp_sl_pairs(tp_sl_pairs: list[tuple[float, float]]) -> list[tuple[float, float]]:
    validated = []
    for tp, sl in tp_sl_pairs:
        tp = float(tp)
        sl = float(sl)
        if tp <= 0 or sl <= 0:
            raise ValueError(f"tp and sl must be positive percentages, got ({tp}, {sl})")
        validated.append((tp, sl))
    return validated


def parse_tp_sl_pair(value: str) -> tuple[float, float]:
    if ":" not in value:
        raise argparse.ArgumentTypeError("pairs must use TP:SL format, for example 2:1")

    tp_text, sl_text = value.split(":", 1)
    try:
        tp = float(tp_text)
        sl = float(sl_text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid TP:SL pair: {value}") from exc

    if tp <= 0 or sl <= 0:
        raise argparse.ArgumentTypeError("TP and SL must be positive percentages")

    return tp, sl


def read_symbols_from_data_dir(data_dir: Path) -> list[str]:
    if not data_dir.exists():
        raise FileNotFoundError(f"data directory does not exist: {data_dir}")

    return sorted(path.stem.upper() for path in data_dir.glob("*.csv"))


def download_price_data(symbols: list[str], period: str) -> pd.DataFrame | None:
    try:
        data = yf.download(
            symbols,
            period=period,
            auto_adjust=True,
            interval="1d",
            actions=False,
            progress=True,
            multi_level_index=False,
            group_by="ticker",
            threads=True,
        )
    except Exception as exc:
        print(f"Error downloading yfinance price data: {exc}")
        return None

    if data is None or data.empty:
        return None

    return data


def extract_symbol_price_data(downloaded_data: pd.DataFrame | None, symbol: str) -> pd.DataFrame | None:
    if downloaded_data is None:
        return None

    required_cols = set(PRICE_COLUMNS)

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


def normalize_price_data(price_data: pd.DataFrame | None) -> pd.DataFrame | None:
    if price_data is None or price_data.empty:
        return None

    if not set(PRICE_COLUMNS).issubset(price_data.columns):
        return None

    prices = price_data[PRICE_COLUMNS].copy()
    normalized_index = pd.to_datetime(prices.index, utc=True, errors="coerce")
    valid_index = ~pd.isna(normalized_index)
    prices = prices.loc[valid_index]

    if prices.empty:
        return None

    prices.index = pd.DatetimeIndex(normalized_index[valid_index]).tz_convert(None).normalize()
    prices = prices.groupby(level=0).last().sort_index()

    for column in PRICE_COLUMNS:
        prices[column] = pd.to_numeric(prices[column], errors="coerce")

    prices = prices.dropna(subset=PRICE_COLUMNS)
    if prices.empty:
        return None

    return prices


def normalize_feature_dates(feature_data: pd.DataFrame) -> pd.Series:
    if "date" not in feature_data.columns:
        raise ValueError("input CSV must contain a 'date' column")

    dates = pd.to_datetime(feature_data["date"], utc=True, errors="coerce")
    return dates.dt.tz_convert(None).dt.normalize()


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


def add_labels_to_data(
    feature_data: pd.DataFrame,
    prices: pd.DataFrame,
    tp: float,
    sl: float,
    horizon: int,
) -> pd.DataFrame:
    if horizon <= 0:
        raise ValueError("horizon must be greater than 0")

    feature_data = feature_data.drop(columns=["label"], errors="ignore")
    feature_dates = normalize_feature_dates(feature_data)
    price_position_by_date = {
        date: position
        for position, date in enumerate(prices.index)
    }

    keep_positions = []
    labels = []

    for row_position, row_date in enumerate(feature_dates):
        if pd.isna(row_date) or row_date not in price_position_by_date:
            continue

        label = label_for_position(
            prices,
            price_position_by_date[row_date],
            tp,
            sl,
            horizon,
        )
        if label is None:
            continue

        keep_positions.append(row_position)
        labels.append(label)

    labeled_data = feature_data.iloc[keep_positions].copy()
    labeled_data["label"] = labels
    return labeled_data


def build_labeled_data(
    tp_sl_pairs: list[tuple[float, float]],
    data_dir: str | Path = "data",
    output_root: str | Path = "labeled_data",
    horizon: int = 5,
    download_period: str = "10y",
    symbols: list[str] | None = None,
    skip_existing: bool = False,
) -> list[dict]:
    tp_sl_pairs = validate_tp_sl_pairs(tp_sl_pairs)
    data_dir = Path(data_dir)
    output_root = Path(output_root)

    available_symbols = read_symbols_from_data_dir(data_dir)
    if symbols is not None:
        requested_symbols = {symbol.strip().upper() for symbol in symbols if symbol.strip()}
        available_symbols = [symbol for symbol in available_symbols if symbol in requested_symbols]

    if not available_symbols:
        return []

    downloaded_data = download_price_data(available_symbols, period=download_period)

    results = []
    total = len(available_symbols) * len(tp_sl_pairs)

    with tqdm(total=total, desc="labeling", unit="file") as progress:
        for symbol in available_symbols:
            input_path = data_dir / f"{symbol}.csv"
            raw_prices = extract_symbol_price_data(downloaded_data, symbol)
            prices = normalize_price_data(raw_prices)

            try:
                feature_data = pd.read_csv(input_path)
            except Exception as exc:
                feature_data = None
                input_error = f"{type(exc).__name__}: {exc}"
            else:
                input_error = ""

            for tp, sl in tp_sl_pairs:
                pair_dir = output_root / pair_folder_name(tp, sl)
                output_path = pair_dir / f"{symbol}.csv"

                if skip_existing and output_path.exists():
                    result = {
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "status": "skipped_existing",
                        "rows_in": 0,
                        "rows_out": 0,
                        "path": str(output_path),
                        "message": "output already exists",
                    }
                    results.append(result)
                    progress.set_postfix_str(f"{symbol} skipped_existing")
                    progress.update(1)
                    continue

                if prices is None:
                    result = {
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "status": "skipped_missing_prices",
                        "rows_in": 0 if feature_data is None else len(feature_data),
                        "rows_out": 0,
                        "path": "",
                        "message": "missing yfinance High/Low/Close data",
                    }
                    results.append(result)
                    progress.set_postfix_str(f"{symbol} missing_prices")
                    progress.update(1)
                    continue

                if feature_data is None:
                    result = {
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "status": "failed",
                        "rows_in": 0,
                        "rows_out": 0,
                        "path": "",
                        "message": input_error,
                    }
                    results.append(result)
                    progress.set_postfix_str(f"{symbol} failed")
                    progress.update(1)
                    continue

                try:
                    labeled_data = add_labels_to_data(feature_data, prices, tp, sl, horizon)
                except Exception as exc:
                    result = {
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "status": "failed",
                        "rows_in": len(feature_data),
                        "rows_out": 0,
                        "path": "",
                        "message": f"{type(exc).__name__}: {exc}",
                    }
                    results.append(result)
                    progress.set_postfix_str(f"{symbol} failed")
                    progress.update(1)
                    continue

                if labeled_data.empty:
                    result = {
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "status": "skipped_no_rows",
                        "rows_in": len(feature_data),
                        "rows_out": 0,
                        "path": "",
                        "message": "no rows could be labeled",
                    }
                    results.append(result)
                    progress.set_postfix_str(f"{symbol} no_rows")
                    progress.update(1)
                    continue

                pair_dir.mkdir(parents=True, exist_ok=True)
                labeled_data.to_csv(output_path, index=False)

                result = {
                    "symbol": symbol,
                    "tp": tp,
                    "sl": sl,
                    "status": "written",
                    "rows_in": len(feature_data),
                    "rows_out": len(labeled_data),
                    "path": str(output_path),
                    "message": "",
                }
                results.append(result)
                progress.set_postfix_str(f"{symbol} written rows={len(labeled_data)}")
                progress.update(1)

    return results


def print_summary(results: list[dict]) -> None:
    status_counts = {}
    for result in results:
        status = result["status"]
        status_counts[status] = status_counts.get(status, 0) + 1

    print()
    print("Summary")
    print("-" * 72)
    for status, count in sorted(status_counts.items()):
        print(f"{status:24} {count}")

    print()
    print("Results")
    print("-" * 72)
    for result in results:
        pair = pair_folder_name(result["tp"], result["sl"])
        detail = result.get("path") or result.get("message", "")
        print(
            f"{result['symbol']:8} {pair:18} {result['status']:24} "
            f"rows={result['rows_out']:<6} {detail}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Create TP/SL labeled copies of historical feature CSVs.")
    parser.add_argument("--pairs", nargs="+", type=parse_tp_sl_pair, required=True, help="TP:SL pairs, e.g. 2:1 3:2.")
    parser.add_argument("--data-dir", default="data", help="Input folder containing {symbol}.csv files.")
    parser.add_argument("--output-root", default="labeled_data", help="Output root folder.")
    parser.add_argument("--horizon", type=int, default=5, help="Number of future market days to check.")
    parser.add_argument("--download-period", default="10y", help="yfinance period to download, e.g. 10y or max.")
    parser.add_argument("--symbols", nargs="*", help="Optional symbol subset, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--skip-existing", action="store_true", help="Skip output CSVs that already exist.")
    args = parser.parse_args()

    results = build_labeled_data(
        tp_sl_pairs=args.pairs,
        data_dir=args.data_dir,
        output_root=args.output_root,
        horizon=args.horizon,
        download_period=args.download_period,
        symbols=args.symbols,
        skip_existing=args.skip_existing,
    )

    if not results:
        print("No symbols to label.")
        return

    print_summary(results)


if __name__ == "__main__":
    main()
