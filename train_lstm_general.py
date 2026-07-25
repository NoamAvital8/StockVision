from __future__ import annotations

import argparse
import json
import math
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.preprocessing import StandardScaler
from torch import nn
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

from train_lstm_per_symbol import (
    LSTMClassifier,
    evaluate_model,
    find_symbol_csvs,
    load_symbol_dataset,
    make_thresholds,
    safe_divide,
    score_validation,
    set_seed,
    split_sequence_counts,
    threshold_metrics,
)


@dataclass
class SymbolRecord:
    symbol: str
    path: Path
    features: pd.DataFrame
    labels: pd.Series
    dates: pd.Series
    sequence_count: int = 0
    train_count: int = 0
    val_count: int = 0
    test_count: int = 0
    scaled_features: np.ndarray | None = None
    labels_array: np.ndarray | None = None


class GlobalSequenceDataset(Dataset):
    def __init__(
        self,
        records: list[SymbolRecord],
        refs: list[tuple[int, int]],
        lookback: int,
    ) -> None:
        self.records = records
        self.refs = refs
        self.lookback = lookback

    def __len__(self) -> int:
        return len(self.refs)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, torch.Tensor]:
        record_index, target_position = self.refs[index]
        record = self.records[record_index]

        if record.scaled_features is None or record.labels_array is None:
            raise RuntimeError("record was not preprocessed")

        start_position = target_position - self.lookback + 1
        sequence = record.scaled_features[start_position: target_position + 1]
        label = record.labels_array[target_position]

        return torch.from_numpy(sequence), torch.tensor(label, dtype=torch.float32)


def load_records(
    data_dir: Path,
    symbols: list[str] | None,
    include_symbol_one_hot: bool,
) -> tuple[list[SymbolRecord], list[dict]]:
    csv_paths = find_symbol_csvs(data_dir, symbols)
    records = []
    skipped = []

    for csv_path in csv_paths:
        symbol = csv_path.stem.upper()
        try:
            features, labels, dates = load_symbol_dataset(csv_path)
        except Exception as exc:
            skipped.append({
                "symbol": symbol,
                "path": str(csv_path),
                "reason": f"{type(exc).__name__}: {exc}",
            })
            continue

        records.append(SymbolRecord(
            symbol=symbol,
            path=csv_path,
            features=features,
            labels=labels,
            dates=dates,
        ))

    if include_symbol_one_hot and records:
        for record in records:
            record.features[f"symbol_{record.symbol}"] = 1.0

    return align_feature_columns(records, include_symbol_one_hot), skipped


def align_feature_columns(
    records: list[SymbolRecord],
    include_symbol_one_hot: bool,
) -> list[SymbolRecord]:
    seen = set()
    feature_columns = []

    for record in records:
        for column in record.features.columns:
            if column not in seen:
                seen.add(column)
                feature_columns.append(column)

    symbol_columns = [
        column
        for column in feature_columns
        if include_symbol_one_hot and column.startswith("symbol_")
    ]

    for record in records:
        record.features = record.features.reindex(columns=feature_columns)
        for column in symbol_columns:
            record.features[column] = record.features[column].fillna(0)

    return records


def prepare_records(
    records: list[SymbolRecord],
    lookback: int,
) -> tuple[list[SymbolRecord], list[dict], StandardScaler, pd.Series, list[str]]:
    usable_records = []
    skipped = []
    train_feature_frames = []

    for record in records:
        sequence_count = len(record.features) - lookback + 1
        train_count, val_count, test_count = split_sequence_counts(sequence_count)

        if min(train_count, val_count, test_count) <= 0:
            skipped.append({
                "symbol": record.symbol,
                "path": str(record.path),
                "reason": f"not enough rows for lookback={lookback} and 70/15/15 split",
            })
            continue

        record.sequence_count = sequence_count
        record.train_count = train_count
        record.val_count = val_count
        record.test_count = test_count

        train_last_row = lookback + train_count - 2
        train_feature_frames.append(record.features.iloc[: train_last_row + 1])
        usable_records.append(record)

    if not usable_records:
        raise ValueError("no usable symbols after lookback/split checks")

    train_features = pd.concat(train_feature_frames, ignore_index=True)
    fill_values = train_features.median().fillna(0)
    train_features = train_features.fillna(fill_values).fillna(0)

    scaler = StandardScaler()
    scaler.fit(train_features)

    feature_columns = list(usable_records[0].features.columns)
    for record in usable_records:
        features = record.features.fillna(fill_values).fillna(0)
        record.scaled_features = scaler.transform(features).astype(np.float32)
        record.labels_array = record.labels.to_numpy(dtype=np.float32)

    return usable_records, skipped, scaler, fill_values, feature_columns


def build_refs(
    records: list[SymbolRecord],
    lookback: int,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int]]]:
    train_refs = []
    val_refs = []
    test_refs = []

    for record_index, record in enumerate(records):
        train_end = record.train_count
        val_end = record.train_count + record.val_count

        for sequence_index in range(record.sequence_count):
            target_position = sequence_index + lookback - 1
            ref = (record_index, target_position)

            if sequence_index < train_end:
                train_refs.append(ref)
            elif sequence_index < val_end:
                val_refs.append(ref)
            else:
                test_refs.append(ref)

    return train_refs, val_refs, test_refs


def labels_for_refs(records: list[SymbolRecord], refs: list[tuple[int, int]]) -> np.ndarray:
    labels = []
    for record_index, target_position in refs:
        record = records[record_index]
        if record.labels_array is None:
            raise RuntimeError("record was not preprocessed")
        labels.append(record.labels_array[target_position])
    return np.array(labels, dtype=np.float32)


def metadata_for_refs(records: list[SymbolRecord], refs: list[tuple[int, int]]) -> pd.DataFrame:
    rows = []
    for record_index, target_position in refs:
        record = records[record_index]
        rows.append({
            "symbol": record.symbol,
            "date": record.dates.iloc[target_position].strftime("%Y-%m-%d"),
        })
    return pd.DataFrame(rows)


def make_loader(
    records: list[SymbolRecord],
    refs: list[tuple[int, int]],
    lookback: int,
    batch_size: int,
    shuffle: bool,
    device: torch.device,
) -> DataLoader:
    dataset = GlobalSequenceDataset(records=records, refs=refs, lookback=lookback)
    return DataLoader(
        dataset,
        batch_size=batch_size,
        shuffle=shuffle,
        pin_memory=device.type == "cuda",
    )


def save_artifacts(
    artifact_dir: Path,
    model: nn.Module,
    model_config: dict,
    scaler: StandardScaler,
    fill_values: pd.Series,
    feature_columns: list[str],
    metrics: dict,
    history: list[dict],
    threshold_report: pd.DataFrame,
    predictions: pd.DataFrame,
    skipped_symbols: list[dict],
) -> None:
    artifact_dir.mkdir(parents=True, exist_ok=True)

    torch.save(
        {
            "model_state_dict": model.state_dict(),
            "model_config": model_config,
        },
        artifact_dir / "model.pt",
    )

    preprocessing = {
        "feature_columns": feature_columns,
        "fill_values": fill_values.to_dict(),
        "scaler_mean": scaler.mean_.tolist(),
        "scaler_scale": scaler.scale_.tolist(),
    }
    with open(artifact_dir / "preprocessing.json", "w", encoding="utf-8") as file:
        json.dump(preprocessing, file, indent=2)

    with open(artifact_dir / "metrics.json", "w", encoding="utf-8") as file:
        json.dump({**metrics, "history": history}, file, indent=2)

    threshold_report.to_csv(artifact_dir / "threshold_metrics.csv", index=False)
    predictions.to_csv(artifact_dir / "test_predictions.csv", index=False)
    pd.DataFrame(skipped_symbols).to_csv(artifact_dir / "skipped_symbols.csv", index=False)


def print_threshold_report(result: dict) -> None:
    print()
    print("=" * 96)
    print(
        f"GENERAL LSTM | best_epoch={result['best_epoch']} | "
        f"val_auc={result['best_val_auc']:.4f} | test_auc={result['test_auc']:.4f} | "
        f"test_pos={result['test_positive_pct']:.2f}% | pos_weight={result['pos_weight_used']:.2f}"
    )
    print("-" * 96)
    columns = [
        "threshold",
        "predicted_positive",
        "actual_positive",
        "true_positive",
        "false_positive",
        "precision",
        "recall",
        "f1",
        "accuracy",
        "predicted_positive_pct",
    ]
    print(result["threshold_metrics"][columns].to_string(index=False))


def train_lstm_general(
    data_dir: str | Path,
    output_root: str | Path = "model_artifacts/lstm_general",
    symbols: list[str] | None = None,
    lookback: int = 30,
    epochs: int = 30,
    batch_size: int = 256,
    hidden_size: int = 64,
    num_layers: int = 1,
    dropout: float = 0.2,
    learning_rate: float = 1e-3,
    weight_decay: float = 1e-4,
    selection_metric: str = "val_auc",
    positive_weight_multiplier: float = 1.0,
    include_symbol_one_hot: bool = False,
    threshold_start: float = 0.5,
    threshold_stop: float = 1.0,
    threshold_step: float = 0.05,
    seed: int = 42,
    cpu: bool = False,
    save_model: bool = True,
) -> dict:
    if positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")

    set_seed(seed)

    data_dir = Path(data_dir)
    dataset_name = data_dir.name
    artifact_dir = Path(output_root) / dataset_name
    device = torch.device("cpu" if cpu or not torch.cuda.is_available() else "cuda")
    thresholds = make_thresholds(threshold_start, threshold_stop, threshold_step)

    print(f"Dataset: {data_dir}")
    print(f"Device: {device}")
    print(f"Output: {artifact_dir}")

    records, skipped_load = load_records(data_dir, symbols, include_symbol_one_hot)
    records, skipped_prepare, scaler, fill_values, feature_columns = prepare_records(records, lookback)
    skipped_symbols = skipped_load + skipped_prepare

    train_refs, val_refs, test_refs = build_refs(records, lookback)
    train_labels = labels_for_refs(records, train_refs)
    val_labels = labels_for_refs(records, val_refs)
    test_labels = labels_for_refs(records, test_refs)

    positive_count = float(train_labels.sum())
    negative_count = float(len(train_labels) - positive_count)
    if positive_count == 0 or negative_count == 0:
        base_pos_weight = 1.0
    else:
        base_pos_weight = negative_count / positive_count

    pos_weight_value = base_pos_weight * positive_weight_multiplier
    pos_weight = torch.tensor(pos_weight_value, dtype=torch.float32, device=device)

    train_loader = make_loader(records, train_refs, lookback, batch_size, shuffle=True, device=device)
    val_loader = make_loader(records, val_refs, lookback, batch_size, shuffle=False, device=device)
    test_loader = make_loader(records, test_refs, lookback, batch_size, shuffle=False, device=device)

    model_config = {
        "input_size": len(feature_columns),
        "hidden_size": hidden_size,
        "num_layers": num_layers,
        "dropout": dropout,
        "lookback": lookback,
        "include_symbol_one_hot": include_symbol_one_hot,
    }
    model = LSTMClassifier(
        input_size=model_config["input_size"],
        hidden_size=hidden_size,
        num_layers=num_layers,
        dropout=dropout,
    ).to(device)

    criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate, weight_decay=weight_decay)

    best_score = -math.inf
    best_state = deepcopy(model.state_dict())
    best_epoch = 0
    best_val_metrics = None
    history = []

    print(f"Usable symbols: {len(records)}")
    print(f"Skipped symbols: {len(skipped_symbols)}")
    print(f"Features: {len(feature_columns)}")
    print(f"Train/Val/Test sequences: {len(train_refs)}/{len(val_refs)}/{len(test_refs)}")
    print(
        f"Positive rates: train={safe_divide(float(train_labels.sum()), len(train_labels)) * 100:.2f}% "
        f"val={safe_divide(float(val_labels.sum()), len(val_labels)) * 100:.2f}% "
        f"test={safe_divide(float(test_labels.sum()), len(test_labels)) * 100:.2f}%"
    )
    print(f"pos_weight: {pos_weight_value:.4f}")

    for epoch in tqdm(range(1, epochs + 1), desc="epochs", unit="epoch"):
        model.train()
        train_losses = []

        for x_batch, y_batch in train_loader:
            x_batch = x_batch.to(device)
            y_batch = y_batch.to(device)

            optimizer.zero_grad()
            logits = model(x_batch)
            loss = criterion(logits, y_batch)
            loss.backward()
            optimizer.step()
            train_losses.append(float(loss.item()) * len(y_batch))

        val_metrics = evaluate_model(model, val_loader, criterion, device)
        val_score = score_validation(val_metrics, selection_metric)
        train_loss = safe_divide(sum(train_losses), len(train_refs))

        history.append({
            "epoch": epoch,
            "train_loss": train_loss,
            "val_loss": val_metrics["loss"],
            "val_auc": val_metrics["auc"],
            "val_accuracy": val_metrics["accuracy"],
            "val_precision": val_metrics["precision"],
            "val_recall": val_metrics["recall"],
            "val_f1": val_metrics["f1"],
        })

        if val_score > best_score:
            best_score = val_score
            best_state = deepcopy(model.state_dict())
            best_epoch = epoch
            best_val_metrics = val_metrics

    model.load_state_dict(best_state)
    test_metrics = evaluate_model(model, test_loader, criterion, device)
    threshold_report = threshold_metrics(test_metrics["targets"], test_metrics["probabilities"], thresholds)

    predictions = metadata_for_refs(records, test_refs)
    predictions["label"] = test_metrics["targets"].astype(int)
    predictions["probability"] = test_metrics["probabilities"]

    metrics = {
        "status": "trained",
        "dataset": dataset_name,
        "symbols": len(records),
        "skipped_symbols": len(skipped_symbols),
        "features": len(feature_columns),
        "train_sequences": len(train_refs),
        "val_sequences": len(val_refs),
        "test_sequences": len(test_refs),
        "train_positive_pct": safe_divide(float(train_labels.sum()), len(train_labels)) * 100,
        "val_positive_pct": safe_divide(float(val_labels.sum()), len(val_labels)) * 100,
        "test_positive_pct": safe_divide(float(test_labels.sum()), len(test_labels)) * 100,
        "train_positive_count": int(positive_count),
        "train_negative_count": int(negative_count),
        "base_pos_weight": float(base_pos_weight),
        "positive_weight_multiplier": float(positive_weight_multiplier),
        "pos_weight_used": float(pos_weight_value),
        "best_epoch": int(best_epoch),
        "selection_metric": selection_metric,
        "best_val_loss": float(best_val_metrics["loss"]) if best_val_metrics else math.nan,
        "best_val_auc": float(best_val_metrics["auc"]) if best_val_metrics else math.nan,
        "best_val_precision": float(best_val_metrics["precision"]) if best_val_metrics else math.nan,
        "best_val_recall": float(best_val_metrics["recall"]) if best_val_metrics else math.nan,
        "best_val_f1": float(best_val_metrics["f1"]) if best_val_metrics else math.nan,
        "test_loss": float(test_metrics["loss"]),
        "test_auc": float(test_metrics["auc"]),
        "test_accuracy_at_0p5": float(test_metrics["accuracy"]),
        "test_precision_at_0p5": float(test_metrics["precision"]),
        "test_recall_at_0p5": float(test_metrics["recall"]),
        "test_f1_at_0p5": float(test_metrics["f1"]),
    }

    if save_model:
        save_artifacts(
            artifact_dir=artifact_dir,
            model=model,
            model_config=model_config,
            scaler=scaler,
            fill_values=fill_values,
            feature_columns=feature_columns,
            metrics=metrics,
            history=history,
            threshold_report=threshold_report,
            predictions=predictions,
            skipped_symbols=skipped_symbols,
        )

    return {
        **metrics,
        "artifact_dir": str(artifact_dir),
        "threshold_metrics": threshold_report,
        "skipped_symbol_details": skipped_symbols,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Train one general LSTM model over many labeled symbols.")
    parser.add_argument("--data-dir", required=True, help="Folder like labeled_data/tp_4_sl_2.")
    parser.add_argument("--output-root", default="model_artifacts/lstm_general")
    parser.add_argument("--symbols", nargs="*", help="Optional symbols to train, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--lookback", type=int, default=30, help="Number of past rows per LSTM sequence.")
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--hidden-size", type=int, default=64)
    parser.add_argument("--num-layers", type=int, default=1)
    parser.add_argument("--dropout", type=float, default=0.2)
    parser.add_argument("--learning-rate", type=float, default=1e-3)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--selection-metric", choices=["val_auc", "val_f1", "val_loss"], default="val_auc")
    parser.add_argument(
        "--positive-weight-multiplier",
        type=float,
        default=1.0,
        help="Multiply the automatic positive-class loss weight.",
    )
    parser.add_argument(
        "--include-symbol-one-hot",
        action="store_true",
        help="Add one-hot symbol identity columns. Uses more memory; default is shared patterns only.",
    )
    parser.add_argument("--threshold-start", type=float, default=0.5)
    parser.add_argument("--threshold-stop", type=float, default=1.0)
    parser.add_argument("--threshold-step", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cpu", action="store_true", help="Force CPU even if CUDA is available.")
    parser.add_argument("--no-save-model", action="store_true", help="Do not save model artifacts.")
    args = parser.parse_args()

    result = train_lstm_general(
        data_dir=args.data_dir,
        output_root=args.output_root,
        symbols=args.symbols,
        lookback=args.lookback,
        epochs=args.epochs,
        batch_size=args.batch_size,
        hidden_size=args.hidden_size,
        num_layers=args.num_layers,
        dropout=args.dropout,
        learning_rate=args.learning_rate,
        weight_decay=args.weight_decay,
        selection_metric=args.selection_metric,
        positive_weight_multiplier=args.positive_weight_multiplier,
        include_symbol_one_hot=args.include_symbol_one_hot,
        threshold_start=args.threshold_start,
        threshold_stop=args.threshold_stop,
        threshold_step=args.threshold_step,
        seed=args.seed,
        cpu=args.cpu,
        save_model=not args.no_save_model,
    )

    print()
    print("Summary")
    print("-" * 96)
    print(f"status: {result['status']}")
    print(f"symbols: {result['symbols']}")
    print(f"skipped_symbols: {result['skipped_symbols']}")
    print(f"artifact_dir: {result['artifact_dir']}")

    print_threshold_report(result)

    if result["skipped_symbol_details"]:
        print()
        print("Skipped Symbols")
        print("-" * 96)
        print(pd.DataFrame(result["skipped_symbol_details"]).to_string(index=False))


if __name__ == "__main__":
    main()
