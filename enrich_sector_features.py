from __future__ import annotations

import argparse
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf
from tqdm import tqdm


SECTOR_TO_ETF = {
    "Basic Materials": "XLB",
    "Communication Services": "XLC",
    "Consumer Cyclical": "XLY",
    "Consumer Defensive": "XLP",
    "Energy": "XLE",
    "Financial Services": "XLF",
    "Healthcare": "XLV",
    "Industrials": "XLI",
    "Real Estate": "XLRE",
    "Technology": "XLK",
    "Utilities": "XLU",
}

SECTOR_ALIASES = {
    "Consumer Discretionary": "Consumer Cyclical",
    "Consumer Staples": "Consumer Defensive",
    "Financial": "Financial Services",
    "Financials": "Financial Services",
    "Health Care": "Healthcare",
    "Materials": "Basic Materials",
}

UNKNOWN_SECTOR = "Unknown"
SECTOR_CHANGE_PREFIX = "sector_etf_"
SECTOR_ONE_HOT_PREFIX = "sector_"


def sanitize_column_name(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "_", value)
    return value.strip("_") or "unknown"


def normalize_sector(sector: str | None) -> str:
    if sector is None or pd.isna(sector) or not str(sector).strip():
        return UNKNOWN_SECTOR

    sector = str(sector).strip()
    return SECTOR_ALIASES.get(sector, sector)


def read_symbols_from_data_dir(data_dir: Path) -> list[str]:
    if not data_dir.exists():
        raise FileNotFoundError(f"data directory does not exist: {data_dir}")

    return sorted(path.stem.upper() for path in data_dir.glob("*.csv"))


def read_sector_cache(cache_path: Path) -> pd.DataFrame:
    if not cache_path.exists():
        return pd.DataFrame(columns=["symbol", "sector", "sector_etf", "error"])

    cache = pd.read_csv(cache_path)
    required_columns = {"symbol", "sector", "sector_etf", "error"}
    for column in required_columns:
        if column not in cache.columns:
            cache[column] = ""

    cache["symbol"] = cache["symbol"].astype(str).str.upper()
    cache["sector"] = cache["sector"].apply(normalize_sector)
    cache["sector_etf"] = cache["sector_etf"].fillna("").astype(str).str.upper()
    cache["error"] = cache["error"].fillna("").astype(str)
    return cache[["symbol", "sector", "sector_etf", "error"]].drop_duplicates("symbol", keep="last")


def write_sector_cache(cache_path: Path, cache: pd.DataFrame) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache.sort_values("symbol").to_csv(cache_path, index=False)


def fetch_symbol_sector(symbol: str) -> dict:
    try:
        info = yf.Ticker(symbol).get_info()
        sector = normalize_sector(info.get("sector") if isinstance(info, dict) else None)
        sector_etf = SECTOR_TO_ETF.get(sector, "")

        return {
            "symbol": symbol,
            "sector": sector,
            "sector_etf": sector_etf,
            "error": "" if sector != UNKNOWN_SECTOR else "sector missing from yfinance",
        }
    except Exception as exc:
        return {
            "symbol": symbol,
            "sector": UNKNOWN_SECTOR,
            "sector_etf": "",
            "error": f"{type(exc).__name__}: {exc}",
        }


def load_symbol_sector_map(
    symbols: list[str],
    cache_path: Path,
    refresh: bool = False,
    workers: int = 4,
) -> pd.DataFrame:
    cache = pd.DataFrame(columns=["symbol", "sector", "sector_etf", "error"]) if refresh else read_sector_cache(cache_path)
    cached_symbols = set(cache["symbol"]) if not cache.empty else set()
    missing_symbols = [symbol for symbol in symbols if symbol not in cached_symbols]

    fetched_rows = []
    if missing_symbols:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            futures = {
                executor.submit(fetch_symbol_sector, symbol): symbol
                for symbol in missing_symbols
            }

            with tqdm(total=len(futures), desc="sector info", unit="symbol") as progress:
                for future in as_completed(futures):
                    fetched_rows.append(future.result())
                    progress.update(1)

    if fetched_rows:
        fetched = pd.DataFrame(fetched_rows)
        cache = pd.concat([cache, fetched], ignore_index=True)
        cache = cache.drop_duplicates("symbol", keep="last")
        write_sector_cache(cache_path, cache)

    selected = cache[cache["symbol"].isin(symbols)].copy()
    selected["sector"] = selected["sector"].apply(normalize_sector)
    selected["sector_etf"] = selected["sector"].map(SECTOR_TO_ETF).fillna("")
    selected = selected.drop_duplicates("symbol", keep="last")
    return selected.set_index("symbol")


def print_sector_summary(sector_map: pd.DataFrame) -> None:
    summary = (
        sector_map.reset_index()
        .groupby(["sector", "sector_etf"], dropna=False)
        .size()
        .reset_index(name="symbols")
        .sort_values(["sector", "sector_etf"])
    )

    print()
    print("Sector Summary")
    print("-" * 72)
    print(f"Different sectors in selected data: {summary['sector'].nunique()}")
    print(summary.to_string(index=False))


def download_sector_pct_changes(period: str = "10y", interval: str = "1d") -> pd.DataFrame:
    sector_tickers = sorted(set(SECTOR_TO_ETF.values()))
    data = yf.download(
        sector_tickers,
        period=period,
        interval=interval,
        auto_adjust=True,
        progress=True,
        group_by="column",
        threads=True,
    )

    if data is None or data.empty:
        raise RuntimeError("no sector ETF data downloaded")

    close = data["Close"] if isinstance(data.columns, pd.MultiIndex) else data
    close = close.rename(columns={ticker: ticker.lower() for ticker in sector_tickers})

    pct_changes = pd.DataFrame({
        column: close[column].dropna().pct_change(fill_method=None) * 100
        for column in close.columns
    }).reindex(close.index).ffill()

    index = pd.to_datetime(pct_changes.index, utc=True, errors="coerce")
    valid_index = ~pd.isna(index)
    pct_changes = pct_changes.loc[valid_index]
    pct_changes.index = pd.DatetimeIndex(index[valid_index]).tz_convert(None).normalize()
    pct_changes = pct_changes.groupby(level=0).last().sort_index()
    pct_changes = pct_changes.add_prefix(SECTOR_CHANGE_PREFIX).add_suffix("_pct_change")
    return pct_changes


def normalize_dates(series: pd.Series) -> pd.Series:
    dates = pd.to_datetime(series, utc=True, errors="coerce")
    return dates.dt.tz_convert(None).dt.normalize()


def drop_existing_sector_columns(data: pd.DataFrame) -> pd.DataFrame:
    sector_columns = [
        column
        for column in data.columns
        if column.startswith(SECTOR_CHANGE_PREFIX)
        or (column.startswith(SECTOR_ONE_HOT_PREFIX) and not column.startswith(SECTOR_CHANGE_PREFIX))
    ]
    return data.drop(columns=sector_columns, errors="ignore")


def add_sector_features(
    data: pd.DataFrame,
    symbol: str,
    sector_map: pd.DataFrame,
    sector_pct_changes: pd.DataFrame,
    sector_columns: list[str],
) -> pd.DataFrame:
    if "date" not in data.columns:
        raise ValueError("input CSV must contain a 'date' column")

    data = drop_existing_sector_columns(data)
    label = data.pop("label") if "label" in data.columns else None

    sector = sector_map.loc[symbol, "sector"] if symbol in sector_map.index else UNKNOWN_SECTOR
    sector = normalize_sector(sector)

    for column in sector_columns:
        data[column] = 0

    sector_column = f"{SECTOR_ONE_HOT_PREFIX}{sanitize_column_name(sector)}"
    if sector_column in data.columns:
        data[sector_column] = 1

    dates = normalize_dates(data["date"])
    matched_sector_changes = sector_pct_changes.reindex(dates, method="ffill").reset_index(drop=True)
    matched_sector_changes = matched_sector_changes.fillna(0)

    for column in matched_sector_changes.columns:
        data[column] = matched_sector_changes[column].to_numpy()

    if label is not None:
        data["label"] = label

    return data


def enrich_sector_features(
    data_dir: str | Path = "data",
    output_dir: str | Path = "data_with_sectors",
    symbols: list[str] | None = None,
    sector_cache: str | Path = "symbol_sectors.csv",
    download_period: str = "10y",
    sector_workers: int = 4,
    refresh_sectors: bool = False,
    skip_existing: bool = False,
) -> list[dict]:
    data_dir = Path(data_dir)
    output_dir = Path(output_dir)
    sector_cache = Path(sector_cache)

    available_symbols = read_symbols_from_data_dir(data_dir)
    if symbols is not None:
        requested_symbols = {symbol.strip().upper() for symbol in symbols if symbol.strip()}
        available_symbols = [symbol for symbol in available_symbols if symbol in requested_symbols]

    if not available_symbols:
        return []

    sector_map = load_symbol_sector_map(
        available_symbols,
        cache_path=sector_cache,
        refresh=refresh_sectors,
        workers=sector_workers,
    )
    print_sector_summary(sector_map)

    print()
    print(f"Downloading sector ETF changes with period={download_period}")
    sector_pct_changes = download_sector_pct_changes(period=download_period)

    sectors_in_data = sorted(sector_map["sector"].dropna().map(normalize_sector).unique())
    sector_columns = [
        f"{SECTOR_ONE_HOT_PREFIX}{sanitize_column_name(sector)}"
        for sector in sectors_in_data
    ]

    output_dir.mkdir(parents=True, exist_ok=True)
    results = []

    with tqdm(total=len(available_symbols), desc="enrich", unit="symbol") as progress:
        for symbol in available_symbols:
            input_path = data_dir / f"{symbol}.csv"
            output_path = output_dir / f"{symbol}.csv"

            if skip_existing and output_path.exists():
                results.append({
                    "symbol": symbol,
                    "status": "skipped_existing",
                    "rows": 0,
                    "path": str(output_path),
                    "message": "output already exists",
                })
                progress.set_postfix_str(f"{symbol} skipped_existing")
                progress.update(1)
                continue

            try:
                data = pd.read_csv(input_path)
                enriched = add_sector_features(
                    data=data,
                    symbol=symbol,
                    sector_map=sector_map,
                    sector_pct_changes=sector_pct_changes,
                    sector_columns=sector_columns,
                )
                enriched.to_csv(output_path, index=False)
            except Exception as exc:
                results.append({
                    "symbol": symbol,
                    "status": "failed",
                    "rows": 0,
                    "path": "",
                    "message": f"{type(exc).__name__}: {exc}",
                })
                progress.set_postfix_str(f"{symbol} failed")
                progress.update(1)
                continue

            results.append({
                "symbol": symbol,
                "status": "written",
                "rows": len(enriched),
                "path": str(output_path),
                "message": "",
            })
            progress.set_postfix_str(f"{symbol} written rows={len(enriched)}")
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
        print(f"{status:18} {count}")

    print()
    print("Results")
    print("-" * 72)
    for result in results:
        detail = result.get("path") or result.get("message", "")
        print(f"{result['symbol']:8} {result['status']:18} rows={result['rows']:<6} {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Add sector one-hot and sector ETF pct-change features to CSVs.")
    parser.add_argument("--data-dir", default="data", help="Input folder containing {symbol}.csv files.")
    parser.add_argument("--output-dir", default="data_with_sectors", help="Output folder for enriched CSVs.")
    parser.add_argument("--symbols", nargs="*", help="Optional symbols to enrich, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--sector-cache", default="symbol_sectors.csv", help="Local cache for symbol sector mapping.")
    parser.add_argument("--download-period", default="10y", help="yfinance period for sector ETFs.")
    parser.add_argument("--sector-workers", type=int, default=4, help="Threads for fetching missing sector info.")
    parser.add_argument("--refresh-sectors", action="store_true", help="Ignore existing sector cache and refetch.")
    parser.add_argument("--skip-existing", action="store_true", help="Skip output CSVs that already exist.")
    args = parser.parse_args()

    results = enrich_sector_features(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        symbols=args.symbols,
        sector_cache=args.sector_cache,
        download_period=args.download_period,
        sector_workers=args.sector_workers,
        refresh_sectors=args.refresh_sectors,
        skip_existing=args.skip_existing,
    )

    if not results:
        print("No symbols to enrich.")
        return

    print_summary(results)


if __name__ == "__main__":
    main()
