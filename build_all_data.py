from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from label_historical_data import (
    add_labels_to_data,
    download_price_data,
    extract_symbol_price_data,
    normalize_price_data,
    parse_tp_sl_pair,
    pair_folder_name,
    read_symbols_from_data_dir,
    validate_tp_sl_pairs,
)


def read_feature_csvs(data_dir: Path, symbols: list[str]) -> pd.DataFrame:
    frames = []
    for symbol in tqdm(symbols, desc="read csvs", unit="symbol"):
        path = data_dir / f"{symbol}.csv"
        frame = pd.read_csv(path)
        if "symbol" not in frame.columns:
            frame.insert(0, "symbol", symbol)
        frames.append(frame)

    if not frames:
        return pd.DataFrame()

    all_data = pd.concat(frames, ignore_index=True)
    if "date" in all_data.columns:
        all_data["date"] = pd.to_datetime(all_data["date"], utc=True, errors="coerce").dt.strftime("%Y-%m-%d")
        all_data = all_data.sort_values(["date", "symbol"]).reset_index(drop=True)

    return all_data


def load_source_symbols(data_dir: Path, symbols: list[str] | None) -> list[str]:
    available_symbols = read_symbols_from_data_dir(data_dir)
    if symbols is None:
        return available_symbols

    requested = {symbol.strip().upper() for symbol in symbols if symbol.strip()}
    return [symbol for symbol in available_symbols if symbol in requested]


def build_all_data_parquets(
    data_dir: str | Path = "data_with_sectors",
    output_dir: str | Path = "all_data",
    tp_sl_pairs: list[tuple[float, float]] | None = None,
    symbols: list[str] | None = None,
    horizon: int = 5,
    download_period: str = "10y",
    skip_existing: bool = False,
) -> list[dict]:
    data_dir = Path(data_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    if tp_sl_pairs is None:
        tp_sl_pairs = [(2, 1), (3, 1), (4, 2)]
    tp_sl_pairs = validate_tp_sl_pairs(tp_sl_pairs)

    selected_symbols = load_source_symbols(data_dir, symbols)
    if not selected_symbols:
        return []

    all_data_path = output_dir / "all_data.parquet"
    if skip_existing and all_data_path.exists():
        all_data = pd.read_parquet(all_data_path)
    else:
        all_data = read_feature_csvs(data_dir, selected_symbols)
        all_data.to_parquet(all_data_path, index=False)

    print(f"Saved merged feature data: {all_data_path} rows={len(all_data)} cols={len(all_data.columns)}")

    print(f"Downloading yfinance prices for {len(selected_symbols)} symbols with period={download_period}")
    downloaded_data = download_price_data(selected_symbols, period=download_period)

    results = [{
        "dataset": "all_data",
        "status": "written" if not (skip_existing and all_data_path.exists()) else "skipped_existing",
        "rows": len(all_data),
        "path": str(all_data_path),
        "message": "",
    }]

    total = len(selected_symbols) * len(tp_sl_pairs)
    labeled_frames_by_pair = {pair: [] for pair in tp_sl_pairs}
    skipped = []

    with tqdm(total=total, desc="label parquet", unit="symbol-pair") as progress:
        for symbol in selected_symbols:
            symbol_data = all_data[all_data["symbol"].astype(str).str.upper() == symbol].copy()
            raw_prices = extract_symbol_price_data(downloaded_data, symbol)
            prices = normalize_price_data(raw_prices)

            for tp, sl in tp_sl_pairs:
                if prices is None:
                    skipped.append({
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "reason": "missing yfinance High/Low/Close data",
                    })
                    progress.set_postfix_str(f"{symbol} missing_prices")
                    progress.update(1)
                    continue

                try:
                    labeled = add_labels_to_data(symbol_data, prices, tp, sl, horizon)
                except Exception as exc:
                    skipped.append({
                        "symbol": symbol,
                        "tp": tp,
                        "sl": sl,
                        "reason": f"{type(exc).__name__}: {exc}",
                    })
                    progress.set_postfix_str(f"{symbol} failed")
                    progress.update(1)
                    continue

                labeled_frames_by_pair[(tp, sl)].append(labeled)
                progress.set_postfix_str(f"{symbol} {pair_folder_name(tp, sl)} rows={len(labeled)}")
                progress.update(1)

    for tp, sl in tp_sl_pairs:
        pair_name = pair_folder_name(tp, sl)
        output_path = output_dir / f"all_data_{pair_name}.parquet"

        if skip_existing and output_path.exists():
            labeled_all = pd.read_parquet(output_path)
            status = "skipped_existing"
        elif labeled_frames_by_pair[(tp, sl)]:
            labeled_all = pd.concat(labeled_frames_by_pair[(tp, sl)], ignore_index=True)
            if "date" in labeled_all.columns:
                labeled_all["date"] = pd.to_datetime(labeled_all["date"], utc=True, errors="coerce").dt.strftime("%Y-%m-%d")
                labeled_all = labeled_all.sort_values(["date", "symbol"]).reset_index(drop=True)
            labeled_all.to_parquet(output_path, index=False)
            status = "written"
        else:
            labeled_all = pd.DataFrame()
            status = "skipped_no_rows"

        results.append({
            "dataset": f"all_data_{pair_name}",
            "status": status,
            "rows": len(labeled_all),
            "path": str(output_path),
            "message": "",
        })

    if skipped:
        skipped_path = output_dir / "label_skipped_symbols.csv"
        pd.DataFrame(skipped).to_csv(skipped_path, index=False)
        results.append({
            "dataset": "label_skipped_symbols",
            "status": "written",
            "rows": len(skipped),
            "path": str(skipped_path),
            "message": "symbols/pairs skipped while labeling",
        })

    return results


def print_summary(results: list[dict]) -> None:
    print()
    print("Summary")
    print("-" * 96)
    for result in results:
        detail = result.get("path") or result.get("message", "")
        print(f"{result['dataset']:28} {result['status']:18} rows={result['rows']:<8} {detail}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge feature CSVs into parquet and build labeled parquet datasets.")
    parser.add_argument("--data-dir", default="data_with_sectors", help="Input feature CSV folder.")
    parser.add_argument("--output-dir", default="all_data", help="Output folder for parquet datasets.")
    parser.add_argument("--pairs", nargs="*", type=parse_tp_sl_pair, default=[(2, 1), (3, 1), (4, 2)])
    parser.add_argument("--symbols", nargs="*", help="Optional symbol subset, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--horizon", type=int, default=5)
    parser.add_argument("--download-period", default="10y")
    parser.add_argument("--skip-existing", action="store_true")
    args = parser.parse_args()

    results = build_all_data_parquets(
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        tp_sl_pairs=args.pairs,
        symbols=args.symbols,
        horizon=args.horizon,
        download_period=args.download_period,
        skip_existing=args.skip_existing,
    )

    if not results:
        print("No data to process.")
        return

    print_summary(results)


if __name__ == "__main__":
    main()
