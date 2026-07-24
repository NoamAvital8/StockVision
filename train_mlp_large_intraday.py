from __future__ import annotations

import argparse
import json
import math
import os
import random
import time
from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import torch
import torch.nn.functional as functional
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    balanced_accuracy_score,
    brier_score_loss,
    f1_score,
    log_loss,
    matthews_corrcoef,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.preprocessing import StandardScaler
from torch import nn
from tqdm import tqdm


DEFAULT_DATA_DIR = Path("intraday_data_200stocks_5m_h3")
DEFAULT_DATA_PATHS = [
    DEFAULT_DATA_DIR / "intraday_data_tp_0p75_sl_0p35.parquet",
    DEFAULT_DATA_DIR / "intraday_data_tp_1_sl_0p5.parquet",
]
DROP_COLUMNS = {"symbol", "date", "label"}
DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"


@dataclass(frozen=True)
class SplitPlan:
    train_end: str
    val_end: str
    train_fraction: float
    val_fraction: float
    test_fraction: float


@dataclass
class DatasetStats:
    total_rows: int
    symbols: int
    split_rows: dict[str, int]
    split_positives: dict[str, int]

    def positive_pct(self, split: str) -> float:
        return safe_divide(self.split_positives[split], self.split_rows[split]) * 100


@dataclass
class PreprocessingState:
    feature_columns: list[str]
    mean: np.ndarray
    scale: np.ndarray
    clip_z: float
    nonfinite_values: int
    fitted_on: str


class StreamingMLP(nn.Module):
    def __init__(self, input_size: int, hidden_sizes: list[int], dropout: float) -> None:
        super().__init__()
        layers: list[nn.Module] = []
        previous_size = input_size

        for hidden_size in hidden_sizes:
            layers.extend(
                [
                    nn.Linear(previous_size, hidden_size),
                    nn.LayerNorm(hidden_size),
                    nn.ReLU(),
                    nn.Dropout(dropout),
                ]
            )
            previous_size = hidden_size

        layers.append(nn.Linear(previous_size, 1))
        self.model = nn.Sequential(*layers)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return self.model(inputs).squeeze(-1)


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def safe_divide(numerator: float, denominator: float) -> float:
    return float(numerator / denominator) if denominator else 0.0


def safe_auc(y_true: np.ndarray, probabilities: np.ndarray) -> float:
    if len(np.unique(y_true)) < 2:
        return math.nan
    return float(roc_auc_score(y_true, probabilities))


def safe_pr_auc(y_true: np.ndarray, probabilities: np.ndarray) -> float:
    if len(np.unique(y_true)) < 2:
        return math.nan
    return float(average_precision_score(y_true, probabilities))


def format_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:d}h {minutes:02d}m {seconds:02d}s"
    if minutes:
        return f"{minutes:d}m {seconds:02d}s"
    return f"{seconds:d}s"


def make_thresholds(start: float, stop: float, step: float) -> list[float]:
    if not 0 <= start < stop <= 1:
        raise ValueError("thresholds must satisfy 0 <= start < stop <= 1")
    if step <= 0:
        raise ValueError("threshold_step must be greater than 0")

    thresholds = []
    value = start
    while value < stop - 1e-12:
        thresholds.append(round(value, 6))
        value += step
    return thresholds


def split_mask(dates: pa.Array, split: str, plan: SplitPlan) -> np.ndarray:
    train_end = pa.scalar(plan.train_end)
    val_end = pa.scalar(plan.val_end)

    if split == "train":
        mask = pc.less_equal(dates, train_end)
    elif split == "val":
        mask = pc.and_(pc.greater(dates, train_end), pc.less_equal(dates, val_end))
    elif split == "test":
        mask = pc.greater(dates, val_end)
    else:
        raise ValueError(f"unknown split: {split}")

    return mask.to_numpy(zero_copy_only=False)


def get_feature_columns(data_path: Path) -> tuple[list[str], int, int]:
    parquet_file = pq.ParquetFile(data_path)
    names = parquet_file.schema_arrow.names
    missing = DROP_COLUMNS - set(names)
    if missing:
        raise ValueError(f"{data_path} is missing required columns: {sorted(missing)}")

    feature_columns = [name for name in names if name not in DROP_COLUMNS]
    invalid_columns = []
    for name in feature_columns:
        field_type = parquet_file.schema_arrow.field(name).type
        if not (
            pa.types.is_boolean(field_type)
            or pa.types.is_floating(field_type)
            or pa.types.is_integer(field_type)
        ):
            invalid_columns.append(f"{name} ({field_type})")

    if invalid_columns:
        raise ValueError(f"non-numeric feature columns in {data_path}: {invalid_columns}")

    return (
        feature_columns,
        parquet_file.metadata.num_rows,
        parquet_file.metadata.num_row_groups,
    )


def validate_datasets(data_paths: list[Path]) -> tuple[list[str], int]:
    first_features: list[str] | None = None
    first_rows: int | None = None

    for data_path in data_paths:
        if not data_path.exists():
            raise FileNotFoundError(data_path)

        feature_columns, rows, row_groups = get_feature_columns(data_path)
        print(
            f"  {data_path.name}: {rows:,} rows, "
            f"{len(feature_columns):,} features, {row_groups} row groups"
        )

        if first_features is None:
            first_features = feature_columns
            first_rows = rows
            continue

        if feature_columns != first_features:
            raise ValueError(f"{data_path} does not have the same feature columns as {data_paths[0]}")
        if rows != first_rows:
            raise ValueError(f"{data_path} does not have the same row count as {data_paths[0]}")

    if first_features is None or first_rows is None:
        raise ValueError("at least one data path is required")
    return first_features, first_rows


def discover_global_split(
    data_path: Path,
    train_fraction: float,
    val_fraction: float,
    scan_batch_rows: int,
) -> tuple[SplitPlan, list[str]]:
    if train_fraction <= 0 or val_fraction <= 0 or train_fraction + val_fraction >= 1:
        raise ValueError("train/validation fractions must be positive and sum to less than 1")

    parquet_file = pq.ParquetFile(data_path)
    total_rows = parquet_file.metadata.num_rows
    date_seconds = np.empty(total_rows, dtype=np.int64)
    symbols: set[str] = set()
    position = 0

    progress = tqdm(
        total=total_rows,
        desc="discover chronological split",
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    for batch in parquet_file.iter_batches(
        batch_size=scan_batch_rows,
        columns=["symbol", "date"],
        use_threads=True,
    ):
        parsed_dates = pc.strptime(
            batch.column(batch.schema.get_field_index("date")),
            format=DATE_FORMAT,
            unit="s",
            error_is_null=False,
        )
        values = parsed_dates.cast(pa.int64()).to_numpy(zero_copy_only=False)
        next_position = position + len(batch)
        date_seconds[position:next_position] = values
        position = next_position

        symbol_values = pc.unique(batch.column(batch.schema.get_field_index("symbol"))).to_pylist()
        symbols.update(str(value).upper() for value in symbol_values if value is not None)
        progress.update(len(batch))
    progress.close()

    train_index = max(0, min(total_rows - 1, int(total_rows * train_fraction) - 1))
    val_index = max(
        train_index + 1,
        min(total_rows - 1, int(total_rows * (train_fraction + val_fraction)) - 1),
    )
    partitioned = np.partition(date_seconds, (train_index, val_index))
    train_end_seconds = int(partitioned[train_index])
    val_end_seconds = int(partitioned[val_index])
    del date_seconds, partitioned

    train_end = pd.Timestamp(train_end_seconds, unit="s", tz="UTC").strftime(DATE_FORMAT)
    val_end = pd.Timestamp(val_end_seconds, unit="s", tz="UTC").strftime(DATE_FORMAT)
    if train_end >= val_end:
        raise ValueError("could not create distinct chronological split boundaries")

    return (
        SplitPlan(
            train_end=train_end,
            val_end=val_end,
            train_fraction=train_fraction,
            val_fraction=val_fraction,
            test_fraction=1 - train_fraction - val_fraction,
        ),
        sorted(symbols),
    )


def scan_dataset_stats(
    data_path: Path,
    plan: SplitPlan,
    scan_batch_rows: int,
) -> DatasetStats:
    parquet_file = pq.ParquetFile(data_path)
    split_rows = {"train": 0, "val": 0, "test": 0}
    split_positives = {"train": 0, "val": 0, "test": 0}
    symbols: set[str] = set()

    progress = tqdm(
        total=parquet_file.metadata.num_rows,
        desc=f"scan labels {data_path.stem}",
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    for batch in parquet_file.iter_batches(
        batch_size=scan_batch_rows,
        columns=["symbol", "date", "label"],
        use_threads=True,
    ):
        dates = batch.column(batch.schema.get_field_index("date"))
        labels = np.asarray(
            batch.column(batch.schema.get_field_index("label")).to_numpy(zero_copy_only=False),
            dtype=np.int8,
        )
        if not np.isin(labels, [0, 1]).all():
            raise ValueError(f"{data_path} contains labels other than 0/1")

        for split in split_rows:
            mask = split_mask(dates, split, plan)
            split_rows[split] += int(mask.sum())
            split_positives[split] += int(labels[mask].sum())

        symbol_values = pc.unique(batch.column(batch.schema.get_field_index("symbol"))).to_pylist()
        symbols.update(str(value).upper() for value in symbol_values if value is not None)
        progress.update(len(batch))
    progress.close()

    return DatasetStats(
        total_rows=parquet_file.metadata.num_rows,
        symbols=len(symbols),
        split_rows=split_rows,
        split_positives=split_positives,
    )


def record_batch_features(batch: pa.RecordBatch, feature_columns: list[str]) -> np.ndarray:
    values = np.empty((len(batch), len(feature_columns)), dtype=np.float32)
    for column_index, name in enumerate(feature_columns):
        column = batch.column(batch.schema.get_field_index(name))
        values[:, column_index] = np.asarray(column.to_numpy(zero_copy_only=False), dtype=np.float32)
    return values


def fill_nonfinite_for_fit(
    values: np.ndarray,
    feature_columns: list[str],
) -> int:
    invalid = ~np.isfinite(values)
    invalid_count = int(invalid.sum())
    if not invalid_count:
        return 0

    unexpected_columns = []
    for column_index, name in enumerate(feature_columns):
        column_invalid = invalid[:, column_index]
        if not column_invalid.any():
            continue
        unexpected_columns.append((name, int(column_invalid.sum())))

    details = ", ".join(
        f"{name}={count:,}" for name, count in unexpected_columns
    )
    raise ValueError(
        "non-finite feature values found; training requires fully populated features "
        f"and performs no imputation: {details}"
    )


def fit_preprocessing(
    data_path: Path,
    feature_columns: list[str],
    plan: SplitPlan,
    scan_batch_rows: int,
    clip_z: float,
) -> PreprocessingState:
    parquet_file = pq.ParquetFile(data_path)
    scaler = StandardScaler()
    nonfinite_values = 0
    fitted_rows = 0
    columns = ["date", *feature_columns]

    progress = tqdm(
        total=parquet_file.metadata.num_rows,
        desc="fit train-only scaler",
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    for batch in parquet_file.iter_batches(
        batch_size=scan_batch_rows,
        columns=columns,
        use_threads=True,
    ):
        mask = split_mask(batch.column(batch.schema.get_field_index("date")), "train", plan)
        if mask.any():
            train_batch = batch.filter(pa.array(mask))
            features = record_batch_features(train_batch, feature_columns)
            nonfinite_values += fill_nonfinite_for_fit(
                features,
                feature_columns=feature_columns,
            )
            scaler.partial_fit(features)
            fitted_rows += len(features)
        progress.update(len(batch))
    progress.close()

    if fitted_rows == 0:
        raise ValueError("the training split is empty")

    mean = np.asarray(scaler.mean_, dtype=np.float32)
    scale = np.asarray(scaler.scale_, dtype=np.float32)
    invalid_stats = ~np.isfinite(mean) | ~np.isfinite(scale)
    if invalid_stats.any():
        invalid_columns = [
            feature_columns[index] for index in np.flatnonzero(invalid_stats)
        ]
        raise ValueError(
            "scaler produced non-finite statistics; no fallback imputation is allowed: "
            f"{invalid_columns}"
        )
    scale[scale <= 0] = 1

    return PreprocessingState(
        feature_columns=feature_columns,
        mean=mean,
        scale=scale,
        clip_z=clip_z,
        nonfinite_values=nonfinite_values,
        fitted_on=str(data_path),
    )


def standardize_features(values: np.ndarray, state: PreprocessingState) -> np.ndarray:
    invalid = ~np.isfinite(values)
    if invalid.any():
        invalid_counts = invalid.sum(axis=0)
        details = ", ".join(
            f"{state.feature_columns[index]}={int(count):,}"
            for index, count in enumerate(invalid_counts)
            if count
        )
        raise ValueError(
            "non-finite feature values reached model preprocessing; "
            f"training performs no imputation: {details}"
        )

    values -= state.mean
    values /= state.scale
    if state.clip_z > 0:
        np.clip(values, -state.clip_z, state.clip_z, out=values)
    return values


def iter_model_batches(
    data_path: Path,
    split: str,
    plan: SplitPlan,
    state: PreprocessingState,
    batch_size: int,
    scan_batch_rows: int,
    shuffle: bool,
    seed: int,
    include_metadata: bool = False,
):
    parquet_file = pq.ParquetFile(data_path)
    row_groups = list(range(parquet_file.metadata.num_row_groups))
    rng = np.random.default_rng(seed)
    if shuffle:
        rng.shuffle(row_groups)

    columns = ["date", "label", *state.feature_columns]
    if include_metadata:
        columns.insert(0, "symbol")

    for batch in parquet_file.iter_batches(
        batch_size=scan_batch_rows,
        row_groups=row_groups,
        columns=columns,
        use_threads=True,
    ):
        mask = split_mask(batch.column(batch.schema.get_field_index("date")), split, plan)
        if not mask.any():
            continue

        filtered = batch.filter(pa.array(mask))
        features = standardize_features(record_batch_features(filtered, state.feature_columns), state)
        labels = np.asarray(
            filtered.column(filtered.schema.get_field_index("label")).to_numpy(zero_copy_only=False),
            dtype=np.float32,
        )

        symbols = None
        dates = None
        if include_metadata:
            symbols = np.asarray(
                filtered.column(filtered.schema.get_field_index("symbol")).to_numpy(zero_copy_only=False),
                dtype=object,
            )
            dates = np.asarray(
                filtered.column(filtered.schema.get_field_index("date")).to_numpy(zero_copy_only=False),
                dtype=object,
            )

        if shuffle:
            order = rng.permutation(len(labels))
            features = features[order]
            labels = labels[order]
            if include_metadata:
                symbols = symbols[order]
                dates = dates[order]

        for start in range(0, len(labels), batch_size):
            stop = min(start + batch_size, len(labels))
            yield (
                features[start:stop],
                labels[start:stop],
                symbols[start:stop] if include_metadata else None,
                dates[start:stop] if include_metadata else None,
            )


def train_epoch(
    model: nn.Module,
    optimizer: torch.optim.Optimizer,
    data_path: Path,
    plan: SplitPlan,
    state: PreprocessingState,
    stats: DatasetStats,
    batch_size: int,
    scan_batch_rows: int,
    pos_weight: torch.Tensor,
    device: torch.device,
    seed: int,
    description: str,
) -> float:
    model.train()
    weighted_loss_sum = 0.0
    rows_seen = 0

    progress = tqdm(
        total=stats.split_rows["train"],
        desc=description,
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    for x_values, y_values, _, _ in iter_model_batches(
        data_path=data_path,
        split="train",
        plan=plan,
        state=state,
        batch_size=batch_size,
        scan_batch_rows=scan_batch_rows,
        shuffle=True,
        seed=seed,
    ):
        inputs = torch.from_numpy(x_values).to(device)
        targets = torch.from_numpy(y_values).to(device)

        optimizer.zero_grad(set_to_none=True)
        logits = model(inputs)
        loss = functional.binary_cross_entropy_with_logits(
            logits,
            targets,
            pos_weight=pos_weight,
        )
        loss.backward()
        optimizer.step()

        batch_rows = len(y_values)
        weighted_loss_sum += float(loss.item()) * batch_rows
        rows_seen += batch_rows
        progress.update(batch_rows)
        progress.set_postfix(loss=f"{safe_divide(weighted_loss_sum, rows_seen):.4f}")
    progress.close()

    return safe_divide(weighted_loss_sum, rows_seen)


def per_symbol_rows(
    accumulator: dict[str, dict[str, int]],
    symbols: np.ndarray,
    targets: np.ndarray,
    probabilities: np.ndarray,
    threshold: float,
) -> None:
    predictions = probabilities >= threshold
    for symbol in np.unique(symbols):
        mask = symbols == symbol
        symbol_targets = targets[mask]
        symbol_predictions = predictions[mask]
        row = accumulator[str(symbol)]
        row["rows"] += int(mask.sum())
        row["actual_positive"] += int(symbol_targets.sum())
        row["predicted_positive"] += int(symbol_predictions.sum())
        row["true_positive"] += int(((symbol_targets == 1) & symbol_predictions).sum())
        row["false_positive"] += int(((symbol_targets == 0) & symbol_predictions).sum())


def evaluate_model(
    model: nn.Module,
    data_path: Path,
    split: str,
    plan: SplitPlan,
    state: PreprocessingState,
    stats: DatasetStats,
    batch_size: int,
    scan_batch_rows: int,
    pos_weight: torch.Tensor,
    device: torch.device,
    description: str,
    predictions_path: Path | None = None,
    per_symbol_threshold: float = 0.90,
) -> dict:
    model.eval()
    loss_sum = 0.0
    rows_seen = 0
    all_probabilities: list[np.ndarray] = []
    all_targets: list[np.ndarray] = []
    symbol_accumulator: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "rows": 0,
            "actual_positive": 0,
            "predicted_positive": 0,
            "true_positive": 0,
            "false_positive": 0,
        }
    )
    writer: pq.ParquetWriter | None = None

    progress = tqdm(
        total=stats.split_rows[split],
        desc=description,
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    try:
        with torch.no_grad():
            for x_values, y_values, symbols, dates in iter_model_batches(
                data_path=data_path,
                split=split,
                plan=plan,
                state=state,
                batch_size=batch_size,
                scan_batch_rows=scan_batch_rows,
                shuffle=False,
                seed=0,
                include_metadata=predictions_path is not None,
            ):
                inputs = torch.from_numpy(x_values).to(device)
                targets = torch.from_numpy(y_values).to(device)
                logits = model(inputs)
                batch_loss = functional.binary_cross_entropy_with_logits(
                    logits,
                    targets,
                    pos_weight=pos_weight,
                    reduction="sum",
                )
                probabilities = torch.sigmoid(logits).cpu().numpy().astype(np.float32)
                target_values = y_values.astype(np.int8, copy=False)

                loss_sum += float(batch_loss.item())
                rows_seen += len(y_values)
                all_probabilities.append(probabilities)
                all_targets.append(target_values)

                if predictions_path is not None:
                    per_symbol_rows(
                        symbol_accumulator,
                        symbols,
                        target_values,
                        probabilities,
                        per_symbol_threshold,
                    )
                    prediction_table = pa.table(
                        {
                            "symbol": pa.array(symbols),
                            "date": pa.array(dates),
                            "label": pa.array(target_values),
                            "probability": pa.array(probabilities),
                        }
                    )
                    if writer is None:
                        predictions_path.parent.mkdir(parents=True, exist_ok=True)
                        writer = pq.ParquetWriter(
                            predictions_path,
                            prediction_table.schema,
                            compression="zstd",
                        )
                    writer.write_table(prediction_table)

                progress.update(len(y_values))
    finally:
        if writer is not None:
            writer.close()
        progress.close()

    if rows_seen == 0:
        raise ValueError(f"{split} split is empty")

    probabilities = np.concatenate(all_probabilities)
    targets = np.concatenate(all_targets).astype(np.int8, copy=False)
    return {
        "loss": safe_divide(loss_sum, rows_seen),
        "probabilities": probabilities,
        "targets": targets,
        "per_symbol": symbol_accumulator,
    }


def classification_metrics(
    targets: np.ndarray,
    probabilities: np.ndarray,
    loss: float,
    threshold: float = 0.5,
) -> dict:
    predictions = probabilities >= threshold
    true_positive = int(((targets == 1) & predictions).sum())
    false_positive = int(((targets == 0) & predictions).sum())
    false_negative = int(((targets == 1) & ~predictions).sum())
    true_negative = int(((targets == 0) & ~predictions).sum())
    clipped_probabilities = np.clip(probabilities.astype(np.float64), 1e-7, 1 - 1e-7)

    return {
        "loss": float(loss),
        "roc_auc": safe_auc(targets, probabilities),
        "pr_auc": safe_pr_auc(targets, probabilities),
        "accuracy": float(accuracy_score(targets, predictions)),
        "balanced_accuracy": float(balanced_accuracy_score(targets, predictions)),
        "precision": float(precision_score(targets, predictions, zero_division=0)),
        "recall": float(recall_score(targets, predictions, zero_division=0)),
        "specificity": safe_divide(true_negative, true_negative + false_positive),
        "f1": float(f1_score(targets, predictions, zero_division=0)),
        "mcc": float(matthews_corrcoef(targets, predictions)),
        "brier_score": float(brier_score_loss(targets, probabilities)),
        "log_loss": float(log_loss(targets, clipped_probabilities, labels=[0, 1])),
        "true_positive": true_positive,
        "false_positive": false_positive,
        "false_negative": false_negative,
        "true_negative": true_negative,
    }


def threshold_metrics(
    targets: np.ndarray,
    probabilities: np.ndarray,
    thresholds: list[float],
) -> pd.DataFrame:
    total = len(targets)
    actual_positive = int(targets.sum())
    actual_negative = total - actual_positive
    base_rate = safe_divide(actual_positive, total)
    rows = []

    for threshold in thresholds:
        predictions = probabilities >= threshold
        predicted_positive = int(predictions.sum())
        true_positive = int(((targets == 1) & predictions).sum())
        false_positive = int(((targets == 0) & predictions).sum())
        false_negative = actual_positive - true_positive
        true_negative = actual_negative - false_positive
        precision = safe_divide(true_positive, predicted_positive)
        recall = safe_divide(true_positive, actual_positive)
        specificity = safe_divide(true_negative, actual_negative)
        f1 = safe_divide(2 * precision * recall, precision + recall)

        rows.append(
            {
                "threshold": threshold,
                "test_rows": total,
                "predicted_positive": predicted_positive,
                "predicted_positive_pct": safe_divide(predicted_positive, total) * 100,
                "actual_positive": actual_positive,
                "true_positive": true_positive,
                "false_positive": false_positive,
                "false_negative": false_negative,
                "true_negative": true_negative,
                "precision": precision,
                "recall": recall,
                "specificity": specificity,
                "f1": f1,
                "accuracy": safe_divide(true_positive + true_negative, total),
                "balanced_accuracy": (recall + specificity) / 2,
                "lift_vs_base_rate": safe_divide(precision, base_rate),
                "mean_score_when_selected": (
                    float(probabilities[predictions].mean()) if predicted_positive else math.nan
                ),
            }
        )
    return pd.DataFrame(rows)


def calibration_metrics(
    targets: np.ndarray,
    probabilities: np.ndarray,
    bins: int = 10,
) -> pd.DataFrame:
    edges = np.linspace(0, 1, bins + 1)
    bin_indices = np.minimum(np.searchsorted(edges, probabilities, side="right") - 1, bins - 1)
    rows = []

    for bin_index in range(bins):
        mask = bin_indices == bin_index
        count = int(mask.sum())
        rows.append(
            {
                "score_from": float(edges[bin_index]),
                "score_to": float(edges[bin_index + 1]),
                "rows": count,
                "rows_pct": safe_divide(count, len(targets)) * 100,
                "mean_score": float(probabilities[mask].mean()) if count else math.nan,
                "actual_positive_pct": (
                    float(targets[mask].mean()) * 100 if count else math.nan
                ),
            }
        )
    return pd.DataFrame(rows)


def probability_summary(targets: np.ndarray, probabilities: np.ndarray) -> dict:
    quantiles = [0, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 1]

    def summarize(values: np.ndarray) -> dict[str, float]:
        if len(values) == 0:
            return {}
        return {
            f"p{int(quantile * 100):02d}": float(value)
            for quantile, value in zip(quantiles, np.quantile(values, quantiles))
        }

    return {
        "all": summarize(probabilities),
        "label_0": summarize(probabilities[targets == 0]),
        "label_1": summarize(probabilities[targets == 1]),
    }


def build_per_symbol_report(
    accumulator: dict[str, dict[str, int]],
    threshold: float,
) -> pd.DataFrame:
    rows = []
    for symbol, values in sorted(accumulator.items()):
        rows_count = values["rows"]
        actual_positive = values["actual_positive"]
        predicted_positive = values["predicted_positive"]
        true_positive = values["true_positive"]
        false_positive = values["false_positive"]
        precision = safe_divide(true_positive, predicted_positive)
        base_rate = safe_divide(actual_positive, rows_count)
        rows.append(
            {
                "symbol": symbol,
                "threshold": threshold,
                **values,
                "positive_rate_pct": base_rate * 100,
                "precision": precision,
                "recall": safe_divide(true_positive, actual_positive),
                "lift_vs_base_rate": safe_divide(precision, base_rate),
                "predicted_positive_pct": safe_divide(predicted_positive, rows_count) * 100,
                "false_negative": actual_positive - true_positive,
                "true_negative": rows_count - actual_positive - false_positive,
            }
        )
    return pd.DataFrame(rows)


def validation_score(metrics: dict, selection_metric: str) -> float:
    if selection_metric == "val_loss":
        return -float(metrics["loss"])
    if selection_metric == "val_pr_auc":
        value = metrics["pr_auc"]
    elif selection_metric == "val_roc_auc":
        value = metrics["roc_auc"]
    elif selection_metric == "val_f1":
        value = metrics["f1"]
    else:
        raise ValueError(f"unknown selection metric: {selection_metric}")

    return float(value) if np.isfinite(value) else -float(metrics["loss"])


def choose_pos_weight(stats: DatasetStats, mode: str, multiplier: float) -> float:
    positive = stats.split_positives["train"]
    negative = stats.split_rows["train"] - positive
    if positive == 0 or negative == 0:
        return 1.0

    balanced_weight = negative / positive
    if mode == "balanced":
        base_weight = balanced_weight
    elif mode == "sqrt":
        base_weight = math.sqrt(balanced_weight)
    elif mode == "none":
        base_weight = 1.0
    else:
        raise ValueError(f"unknown positive weight mode: {mode}")
    return float(base_weight * multiplier)


def save_json(path: Path, value: dict) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(value, file, indent=2, allow_nan=True)


def train_dataset(
    data_path: Path,
    output_root: Path,
    plan: SplitPlan,
    state: PreprocessingState,
    stats: DatasetStats,
    hidden_sizes: list[int],
    dropout: float,
    epochs: int,
    patience: int,
    min_delta: float,
    batch_size: int,
    scan_batch_rows: int,
    learning_rate: float,
    weight_decay: float,
    selection_metric: str,
    pos_weight_mode: str,
    positive_weight_multiplier: float,
    thresholds: list[float],
    per_symbol_threshold: float,
    device: torch.device,
    seed: int,
    save_predictions: bool,
    model_factory: Callable[[int], nn.Module] | None = None,
    model_config_override: dict | None = None,
    model_description: str | None = None,
) -> dict:
    artifact_dir = output_root / data_path.stem
    artifact_dir.mkdir(parents=True, exist_ok=True)
    set_seed(seed)

    pos_weight_value = choose_pos_weight(
        stats,
        mode=pos_weight_mode,
        multiplier=positive_weight_multiplier,
    )
    pos_weight = torch.tensor(pos_weight_value, dtype=torch.float32, device=device)
    if model_factory is None:
        model_config = {
            "architecture": "mlp",
            "input_size": len(state.feature_columns),
            "hidden_sizes": hidden_sizes,
            "dropout": dropout,
        }
        model = StreamingMLP(
            input_size=model_config["input_size"],
            hidden_sizes=hidden_sizes,
            dropout=dropout,
        ).to(device)
        model_description = (
            f"{len(state.feature_columns)} -> {' -> '.join(map(str, hidden_sizes))} -> 1"
        )
    else:
        model_config = dict(model_config_override or {})
        model_config.setdefault("input_size", len(state.feature_columns))
        model = model_factory(len(state.feature_columns)).to(device)
        if model_description is None:
            model_description = model.__class__.__name__
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=learning_rate,
        weight_decay=weight_decay,
    )

    print()
    print("=" * 110)
    print(f"Training: {data_path.name}")
    print(f"Output:   {artifact_dir}")
    print(
        f"Rows train/val/test: {stats.split_rows['train']:,}/"
        f"{stats.split_rows['val']:,}/{stats.split_rows['test']:,}"
    )
    print(
        f"Positive rates: train={stats.positive_pct('train'):.3f}%  "
        f"val={stats.positive_pct('val'):.3f}%  "
        f"test={stats.positive_pct('test'):.3f}%"
    )
    print(
        f"Model: {model_description} | "
        f"pos_weight={pos_weight_value:.4f} ({pos_weight_mode})"
    )
    print(
        f"Best checkpoint metric: {selection_metric} | max epochs={epochs} | "
        f"early-stop patience={patience}"
    )

    best_score = -math.inf
    best_epoch = 0
    best_state = deepcopy(model.state_dict())
    best_val_evaluation: dict | None = None
    history = []
    epochs_without_improvement = 0
    epoch_times: list[float] = []
    training_start = time.perf_counter()

    for epoch in range(1, epochs + 1):
        epoch_start = time.perf_counter()
        train_loss = train_epoch(
            model=model,
            optimizer=optimizer,
            data_path=data_path,
            plan=plan,
            state=state,
            stats=stats,
            batch_size=batch_size,
            scan_batch_rows=scan_batch_rows,
            pos_weight=pos_weight,
            device=device,
            seed=seed + epoch,
            description=f"{data_path.stem} train {epoch}/{epochs}",
        )
        val_evaluation = evaluate_model(
            model=model,
            data_path=data_path,
            split="val",
            plan=plan,
            state=state,
            stats=stats,
            batch_size=batch_size,
            scan_batch_rows=scan_batch_rows,
            pos_weight=pos_weight,
            device=device,
            description=f"{data_path.stem} val   {epoch}/{epochs}",
        )
        val_metrics = classification_metrics(
            val_evaluation["targets"],
            val_evaluation["probabilities"],
            val_evaluation["loss"],
        )
        score = validation_score(val_metrics, selection_metric)

        improved = score > best_score + min_delta
        if improved:
            best_score = score
            best_epoch = epoch
            best_state = deepcopy(model.state_dict())
            best_val_evaluation = val_evaluation
            epochs_without_improvement = 0
        else:
            epochs_without_improvement += 1

        epoch_seconds = time.perf_counter() - epoch_start
        epoch_times.append(epoch_seconds)
        mean_epoch_seconds = float(np.mean(epoch_times))
        remaining_epochs = min(epochs - epoch, max(0, patience - epochs_without_improvement))
        estimated_remaining = mean_epoch_seconds * remaining_epochs

        history.append(
            {
                "epoch": epoch,
                "train_loss": train_loss,
                "val_loss": val_metrics["loss"],
                "val_roc_auc": val_metrics["roc_auc"],
                "val_pr_auc": val_metrics["pr_auc"],
                "val_accuracy": val_metrics["accuracy"],
                "val_balanced_accuracy": val_metrics["balanced_accuracy"],
                "val_precision_at_0p5": val_metrics["precision"],
                "val_recall_at_0p5": val_metrics["recall"],
                "val_f1_at_0p5": val_metrics["f1"],
                "improved": improved,
                "epoch_seconds": epoch_seconds,
            }
        )
        print(
            f"Epoch {epoch:02d}: train_loss={train_loss:.5f} "
            f"val_loss={val_metrics['loss']:.5f} "
            f"val_PR_AUC={val_metrics['pr_auc']:.5f} "
            f"val_ROC_AUC={val_metrics['roc_auc']:.5f} "
            f"{'* best' if improved else ''}"
        )
        print(
            f"          epoch={format_duration(epoch_seconds)} | "
            f"average={format_duration(mean_epoch_seconds)} | "
            f"estimated until stop/max={format_duration(estimated_remaining)}"
        )

        if epochs_without_improvement >= patience:
            print(f"Early stopping: no {selection_metric} improvement for {patience} epochs.")
            break

    if best_val_evaluation is None:
        raise RuntimeError("training did not produce a validation checkpoint")

    model.load_state_dict(best_state)
    predictions_path = artifact_dir / "test_predictions.parquet" if save_predictions else None
    test_evaluation = evaluate_model(
        model=model,
        data_path=data_path,
        split="test",
        plan=plan,
        state=state,
        stats=stats,
        batch_size=batch_size,
        scan_batch_rows=scan_batch_rows,
        pos_weight=pos_weight,
        device=device,
        description=f"{data_path.stem} final test",
        predictions_path=predictions_path,
        per_symbol_threshold=per_symbol_threshold,
    )

    val_metrics = classification_metrics(
        best_val_evaluation["targets"],
        best_val_evaluation["probabilities"],
        best_val_evaluation["loss"],
    )
    test_metrics = classification_metrics(
        test_evaluation["targets"],
        test_evaluation["probabilities"],
        test_evaluation["loss"],
    )
    val_threshold_report = threshold_metrics(
        best_val_evaluation["targets"],
        best_val_evaluation["probabilities"],
        thresholds,
    )
    test_threshold_report = threshold_metrics(
        test_evaluation["targets"],
        test_evaluation["probabilities"],
        thresholds,
    )
    calibration_report = calibration_metrics(
        test_evaluation["targets"],
        test_evaluation["probabilities"],
    )
    per_symbol_report = build_per_symbol_report(
        test_evaluation["per_symbol"],
        threshold=per_symbol_threshold,
    )

    selected_val_row = val_threshold_report.sort_values(
        ["f1", "precision", "threshold"],
        ascending=[False, False, False],
    ).iloc[0]
    selected_threshold = float(selected_val_row["threshold"])
    selected_test_row = test_threshold_report[
        test_threshold_report["threshold"] == selected_threshold
    ].iloc[0]

    total_training_seconds = time.perf_counter() - training_start
    metrics = {
        "status": "trained",
        "dataset": data_path.stem,
        "data_path": str(data_path),
        "rows": stats.total_rows,
        "symbols": stats.symbols,
        "features": len(state.feature_columns),
        "split_plan": asdict(plan),
        "split_rows": stats.split_rows,
        "split_positives": stats.split_positives,
        "positive_pct": {
            split: stats.positive_pct(split) for split in ("train", "val", "test")
        },
        "model_config": model_config,
        "selection_metric": selection_metric,
        "best_epoch": best_epoch,
        "epochs_completed": len(history),
        "early_stopped": len(history) < epochs,
        "pos_weight_mode": pos_weight_mode,
        "positive_weight_multiplier": positive_weight_multiplier,
        "pos_weight_used": pos_weight_value,
        "best_validation": val_metrics,
        "test": test_metrics,
        "validation_selected_threshold": selected_threshold,
        "test_at_validation_selected_threshold": selected_test_row.to_dict(),
        "per_symbol_report_threshold": per_symbol_threshold,
        "probability_summary": probability_summary(
            test_evaluation["targets"],
            test_evaluation["probabilities"],
        ),
        "training_seconds": total_training_seconds,
        "mean_epoch_seconds": float(np.mean(epoch_times)),
        "predictions_path": str(predictions_path) if predictions_path else None,
        "weighted_scores_are_calibrated_probabilities": False,
    }

    torch.save(
        {
            "model_state_dict": best_state,
            "model_config": model_config,
            "feature_columns": state.feature_columns,
            "split_plan": asdict(plan),
        },
        artifact_dir / "model.pt",
    )
    save_json(
        artifact_dir / "preprocessing.json",
        {
            "feature_columns": state.feature_columns,
            "mean": state.mean.tolist(),
            "scale": state.scale.tolist(),
            "clip_z": state.clip_z,
            "nonfinite_training_values": state.nonfinite_values,
            "nonfinite_values_allowed": 0,
            "mean_imputation_enabled": False,
            "fitted_on": state.fitted_on,
        },
    )
    save_json(artifact_dir / "metrics.json", metrics)
    pd.DataFrame(history).to_csv(artifact_dir / "history.csv", index=False)
    val_threshold_report.to_csv(artifact_dir / "validation_threshold_metrics.csv", index=False)
    test_threshold_report.to_csv(artifact_dir / "test_threshold_metrics.csv", index=False)
    calibration_report.to_csv(artifact_dir / "test_calibration.csv", index=False)
    per_symbol_report.to_csv(artifact_dir / "test_per_symbol_metrics.csv", index=False)

    print()
    print("-" * 110)
    print(
        f"BEST epoch={best_epoch} | validation PR-AUC={val_metrics['pr_auc']:.5f} | "
        f"validation ROC-AUC={val_metrics['roc_auc']:.5f}"
    )
    print(
        f"TEST rows={stats.split_rows['test']:,} | positives={stats.positive_pct('test'):.3f}% | "
        f"PR-AUC={test_metrics['pr_auc']:.5f} | ROC-AUC={test_metrics['roc_auc']:.5f} | "
        f"balanced_accuracy@0.5={test_metrics['balanced_accuracy']:.5f} | "
        f"MCC@0.5={test_metrics['mcc']:.5f}"
    )
    print(
        f"At 0.5: precision={test_metrics['precision']:.5f} "
        f"recall={test_metrics['recall']:.5f} F1={test_metrics['f1']:.5f} "
        f"specificity={test_metrics['specificity']:.5f}"
    )
    print(
        f"Validation-selected threshold={selected_threshold:.2f} -> test "
        f"precision={selected_test_row['precision']:.5f}, "
        f"recall={selected_test_row['recall']:.5f}, "
        f"trades/signals={int(selected_test_row['predicted_positive']):,}"
    )
    print()
    print("Test threshold report")
    display_columns = [
        "threshold",
        "predicted_positive",
        "predicted_positive_pct",
        "precision",
        "recall",
        "f1",
        "specificity",
        "lift_vs_base_rate",
    ]
    print(
        test_threshold_report[display_columns].to_string(
            index=False,
            formatters={
                "predicted_positive_pct": "{:.3f}".format,
                "precision": "{:.5f}".format,
                "recall": "{:.5f}".format,
                "f1": "{:.5f}".format,
                "specificity": "{:.5f}".format,
                "lift_vs_base_rate": "{:.2f}".format,
            },
        )
    )
    print(
        f"Finished {data_path.stem} in {format_duration(total_training_seconds)}. "
        f"Artifacts: {artifact_dir}"
    )

    del best_val_evaluation, test_evaluation
    return metrics


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Train validation-selected MLPs on large intraday parquet datasets "
            "without loading the complete feature matrix into RAM."
        )
    )
    parser.add_argument(
        "--data-paths",
        nargs="+",
        type=Path,
        default=DEFAULT_DATA_PATHS,
        help="Labeled parquet files. Defaults to both completed 220-stock label datasets.",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("model_artifacts/intraday_220stocks_mlp"),
    )
    parser.add_argument("--hidden-sizes", nargs="+", type=int, default=[256, 128, 64])
    parser.add_argument("--dropout", type=float, default=0.25)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--min-delta", type=float, default=1e-4)
    parser.add_argument("--batch-size", type=int, default=8192)
    parser.add_argument("--scan-batch-rows", type=int, default=131072)
    parser.add_argument("--learning-rate", type=float, default=1e-3)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument(
        "--selection-metric",
        choices=["val_pr_auc", "val_roc_auc", "val_f1", "val_loss"],
        default="val_pr_auc",
    )
    parser.add_argument(
        "--pos-weight-mode",
        choices=["balanced", "sqrt", "none"],
        default="balanced",
    )
    parser.add_argument("--positive-weight-multiplier", type=float, default=1.0)
    parser.add_argument("--train-fraction", type=float, default=0.70)
    parser.add_argument("--val-fraction", type=float, default=0.15)
    parser.add_argument("--threshold-start", type=float, default=0.50)
    parser.add_argument("--threshold-stop", type=float, default=1.0)
    parser.add_argument("--threshold-step", type=float, default=0.05)
    parser.add_argument("--per-symbol-threshold", type=float, default=0.90)
    parser.add_argument("--clip-z", type=float, default=10.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument(
        "--torch-threads",
        type=int,
        default=0,
        help="CPU threads used by PyTorch. Zero keeps PyTorch's current default.",
    )
    parser.add_argument("--no-save-predictions", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.epochs <= 0 or args.patience <= 0:
        raise ValueError("epochs and patience must be greater than 0")
    if args.batch_size <= 1 or args.scan_batch_rows < args.batch_size:
        raise ValueError("scan_batch_rows must be at least batch_size, and batch_size must exceed 1")
    if args.positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")
    if args.torch_threads < 0:
        raise ValueError("torch_threads cannot be negative")
    if args.torch_threads:
        torch.set_num_threads(args.torch_threads)

    data_paths = [Path(path) for path in args.data_paths]
    thresholds = make_thresholds(
        args.threshold_start,
        args.threshold_stop,
        args.threshold_step,
    )
    device = torch.device("cpu" if args.cpu or not torch.cuda.is_available() else "cuda")
    args.output_root.mkdir(parents=True, exist_ok=True)

    print("Large intraday MLP training")
    print("-" * 110)
    print(f"Datasets: {len(data_paths)}")
    print(f"Device: {device}")
    print(f"PyTorch CPU threads: {torch.get_num_threads()}")
    print(f"Logical CPUs visible: {os.cpu_count()}")
    print(f"Output: {args.output_root.resolve()}")
    print("Inspecting parquet metadata")
    feature_columns, total_rows = validate_datasets(data_paths)
    print(f"Total model rows across both runs: {total_rows * len(data_paths):,}")

    plan, symbols = discover_global_split(
        data_path=data_paths[0],
        train_fraction=args.train_fraction,
        val_fraction=args.val_fraction,
        scan_batch_rows=args.scan_batch_rows,
    )
    print(
        f"Global chronological split: train <= {plan.train_end}, "
        f"validation <= {plan.val_end}, test > {plan.val_end}"
    )
    print(f"Symbols discovered: {len(symbols)}")

    all_stats = {}
    for data_path in data_paths:
        stats = scan_dataset_stats(
            data_path=data_path,
            plan=plan,
            scan_batch_rows=args.scan_batch_rows,
        )
        all_stats[data_path] = stats
        print(
            f"{data_path.stem}: rows={stats.total_rows:,}, "
            f"positive train/val/test={stats.positive_pct('train'):.3f}%/"
            f"{stats.positive_pct('val'):.3f}%/{stats.positive_pct('test'):.3f}%"
        )

    print()
    print(
        "Fitting shared feature preprocessing on the first parquet's training period. "
        "Both parquets have the same rows and feature schema."
    )
    state = fit_preprocessing(
        data_path=data_paths[0],
        feature_columns=feature_columns,
        plan=plan,
        scan_batch_rows=args.scan_batch_rows,
        clip_z=args.clip_z,
    )
    print(
        f"Scaler ready: {len(feature_columns)} features, "
        f"{state.nonfinite_values:,} non-finite training feature values."
    )
    print("Strict finite-value checks: enabled for every feature batch.")
    print("Imputation: disabled.")

    run_start = time.perf_counter()
    results = []
    for model_index, data_path in enumerate(data_paths, start=1):
        print()
        print(f"MODEL {model_index}/{len(data_paths)}")
        result = train_dataset(
            data_path=data_path,
            output_root=args.output_root,
            plan=plan,
            state=state,
            stats=all_stats[data_path],
            hidden_sizes=args.hidden_sizes,
            dropout=args.dropout,
            epochs=args.epochs,
            patience=args.patience,
            min_delta=args.min_delta,
            batch_size=args.batch_size,
            scan_batch_rows=args.scan_batch_rows,
            learning_rate=args.learning_rate,
            weight_decay=args.weight_decay,
            selection_metric=args.selection_metric,
            pos_weight_mode=args.pos_weight_mode,
            positive_weight_multiplier=args.positive_weight_multiplier,
            thresholds=thresholds,
            per_symbol_threshold=args.per_symbol_threshold,
            device=device,
            seed=args.seed + model_index - 1,
            save_predictions=not args.no_save_predictions,
        )
        results.append(result)

        elapsed = time.perf_counter() - run_start
        mean_model_seconds = elapsed / model_index
        remaining = mean_model_seconds * (len(data_paths) - model_index)
        print(
            f"Overall: {model_index}/{len(data_paths)} models complete | "
            f"elapsed={format_duration(elapsed)} | "
            f"estimated remaining={format_duration(remaining)}"
        )

    summary_rows = []
    for result in results:
        summary_rows.append(
            {
                "dataset": result["dataset"],
                "rows": result["rows"],
                "symbols": result["symbols"],
                "features": result["features"],
                "best_epoch": result["best_epoch"],
                "epochs_completed": result["epochs_completed"],
                "pos_weight_used": result["pos_weight_used"],
                "val_pr_auc": result["best_validation"]["pr_auc"],
                "val_roc_auc": result["best_validation"]["roc_auc"],
                "test_pr_auc": result["test"]["pr_auc"],
                "test_roc_auc": result["test"]["roc_auc"],
                "test_precision_at_0p5": result["test"]["precision"],
                "test_recall_at_0p5": result["test"]["recall"],
                "test_f1_at_0p5": result["test"]["f1"],
                "validation_selected_threshold": result["validation_selected_threshold"],
                "training_seconds": result["training_seconds"],
            }
        )
    summary = pd.DataFrame(summary_rows)
    summary.to_csv(args.output_root / "summary.csv", index=False)

    print()
    print("=" * 110)
    print("FINAL SUMMARY")
    print(
        summary[
            [
                "dataset",
                "best_epoch",
                "val_pr_auc",
                "test_pr_auc",
                "test_roc_auc",
                "test_precision_at_0p5",
                "test_recall_at_0p5",
                "training_seconds",
            ]
        ].to_string(index=False)
    )
    print(f"Total training time: {format_duration(time.perf_counter() - run_start)}")
    print(f"Summary saved to: {(args.output_root / 'summary.csv').resolve()}")
    print(
        "Note: balanced positive weighting improves attention to label 1, but sigmoid scores are "
        "ranking scores rather than calibrated real-world probabilities."
    )


if __name__ == "__main__":
    main()
