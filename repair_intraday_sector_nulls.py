from __future__ import annotations

import argparse
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from tqdm import tqdm


DEFAULT_ROOT = Path("intraday_data_200stocks_5m_h3")
DEFAULT_PATHS = [
    DEFAULT_ROOT / "intraday_data.parquet",
    DEFAULT_ROOT / "intraday_data_tp_0p75_sl_0p35.parquet",
    DEFAULT_ROOT / "intraday_data_tp_1_sl_0p5.parquet",
]
TEMP_SUFFIX = ".sector-fix.tmp.parquet"


def count_metadata_nulls(parquet_file: pq.ParquetFile) -> dict[str, int]:
    null_counts = {name: 0 for name in parquet_file.schema_arrow.names}
    for row_group_index in range(parquet_file.metadata.num_row_groups):
        row_group = parquet_file.metadata.row_group(row_group_index)
        for column_index, name in enumerate(parquet_file.schema_arrow.names):
            statistics = row_group.column(column_index).statistics
            if statistics is not None and statistics.null_count is not None:
                null_counts[name] += int(statistics.null_count)
    return null_counts


def fill_and_validate_batch(
    batch: pa.RecordBatch,
    source_path: Path,
) -> tuple[pa.RecordBatch, int]:
    sector_nulls_filled = 0

    for column_index, field in enumerate(batch.schema):
        column = batch.column(column_index)
        if column.null_count:
            if not field.name.startswith("sector_"):
                raise ValueError(
                    f"{source_path}: unexpected nulls in {field.name}: "
                    f"{column.null_count:,}"
                )
            sector_nulls_filled += column.null_count
            column = pc.fill_null(column, pa.scalar(0, type=field.type))
            batch = batch.set_column(column_index, field, column)

        if pa.types.is_floating(field.type):
            nonfinite_mask = pc.invert(pc.is_finite(column))
            nonfinite_count = int(pc.sum(nonfinite_mask).as_py() or 0)
            if nonfinite_count:
                raise ValueError(
                    f"{source_path}: NaN/inf values in {field.name}: "
                    f"{nonfinite_count:,}"
                )

    return batch, sector_nulls_filled


def validate_repaired_file(
    source_rows: int,
    source_schema: pa.Schema,
    repaired_path: Path,
) -> None:
    repaired = pq.ParquetFile(repaired_path)
    try:
        if repaired.metadata.num_rows != source_rows:
            raise ValueError(
                f"{repaired_path}: row count changed from {source_rows:,} "
                f"to {repaired.metadata.num_rows:,}"
            )
        if not repaired.schema_arrow.equals(source_schema, check_metadata=True):
            raise ValueError(f"{repaired_path}: schema changed during repair")

        remaining_nulls = {
            name: count
            for name, count in count_metadata_nulls(repaired).items()
            if count
        }
        if remaining_nulls:
            raise ValueError(f"{repaired_path}: nulls remain after repair: {remaining_nulls}")
    finally:
        repaired.close()


def repair_parquet(path: Path, batch_rows: int = 131072) -> dict:
    path = path.resolve()
    if not path.exists():
        raise FileNotFoundError(path)

    temp_path = path.with_name(path.name + TEMP_SUFFIX)
    if temp_path.exists():
        raise FileExistsError(
            f"temporary file already exists: {temp_path}. "
            "Remove it only if no repair process is currently running."
        )

    source = pq.ParquetFile(path)
    source_rows = source.metadata.num_rows
    source_schema = source.schema_arrow
    compression = source.metadata.row_group(0).column(0).compression.lower()
    source_nulls = count_metadata_nulls(source)
    unexpected_source_nulls = {
        name: count
        for name, count in source_nulls.items()
        if count and not name.startswith("sector_")
    }
    if unexpected_source_nulls:
        raise ValueError(f"{path}: unexpected source nulls: {unexpected_source_nulls}")

    sector_nulls_expected = sum(
        count for name, count in source_nulls.items() if name.startswith("sector_")
    )
    sector_nulls_filled = 0

    print()
    print(f"Repairing: {path}")
    print(f"Rows: {source_rows:,}")
    print(f"Sector nulls expected: {sector_nulls_expected:,}")
    print(f"Temporary output: {temp_path}")

    progress = tqdm(
        total=source_rows,
        desc=path.name,
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    writer: pq.ParquetWriter | None = None
    try:
        writer = pq.ParquetWriter(
            temp_path,
            source.schema_arrow,
            compression=compression,
        )
        for batch in source.iter_batches(
            batch_size=batch_rows,
            use_threads=True,
        ):
            repaired_batch, batch_filled = fill_and_validate_batch(batch, path)
            sector_nulls_filled += batch_filled
            writer.write_batch(repaired_batch, row_group_size=len(repaired_batch))
            progress.update(len(batch))
    except BaseException:
        if writer is not None:
            writer.close()
        source.close()
        progress.close()
        temp_path.unlink(missing_ok=True)
        raise
    else:
        writer.close()
        progress.close()

    if sector_nulls_filled != sector_nulls_expected:
        temp_path.unlink(missing_ok=True)
        raise ValueError(
            f"{path}: expected to fill {sector_nulls_expected:,} sector nulls, "
            f"filled {sector_nulls_filled:,}"
        )

    try:
        validate_repaired_file(source_rows, source_schema, temp_path)
        repaired_size = temp_path.stat().st_size
        source.close()
        os.replace(temp_path, path)
    except BaseException:
        source.close()
        temp_path.unlink(missing_ok=True)
        raise

    print(
        f"Repaired and validated: {path.name} | "
        f"sector nulls filled={sector_nulls_filled:,} | "
        f"remaining null/NaN/inf=0"
    )
    return {
        "path": str(path),
        "rows": source_rows,
        "sector_nulls_filled": sector_nulls_filled,
        "size_bytes": repaired_size,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Replace structural nulls in sector one-hot parquet columns with zero, "
            "while rejecting every other null, NaN, or infinity."
        )
    )
    parser.add_argument("--paths", nargs="+", type=Path, default=DEFAULT_PATHS)
    parser.add_argument("--batch-rows", type=int, default=131072)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.batch_rows <= 0:
        raise ValueError("batch_rows must be greater than 0")

    print(f"Parquets to repair: {len(args.paths)}")
    results = [
        repair_parquet(path=path, batch_rows=args.batch_rows)
        for path in args.paths
    ]

    print()
    print("Repair summary")
    print("-" * 100)
    for result in results:
        print(
            f"{Path(result['path']).name}: rows={result['rows']:,}, "
            f"sector nulls filled={result['sector_nulls_filled']:,}, "
            f"size={result['size_bytes'] / (1024 ** 3):.2f} GB"
        )


if __name__ == "__main__":
    main()
