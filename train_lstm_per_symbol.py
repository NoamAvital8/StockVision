from __future__ import annotations

import argparse
import ast
import json
import math
import random
from copy import deepcopy
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score, roc_auc_score
from sklearn.preprocessing import StandardScaler
from torch import nn
from torch.utils.data import DataLoader, TensorDataset
from tqdm import tqdm


DROP_COLUMNS = {"symbol", "date", "label"}


class LSTMClassifier(nn.Module):
    def __init__(
        self,
        input_size: int,
        hidden_size: int = 64,
        num_layers: int = 1,
        dropout: float = 0.2,
    ) -> None:
        super().__init__()
        lstm_dropout = dropout if num_layers > 1 else 0.0
        self.lstm = nn.LSTM(
            input_size=input_size,
            hidden_size=hidden_size,
            num_layers=num_layers,
            dropout=lstm_dropout,
            batch_first=True,
        )
        self.dropout = nn.Dropout(dropout)
        self.output = nn.Linear(hidden_size, 1)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        _, (hidden, _) = self.lstm(inputs)
        last_hidden = hidden[-1]
        return self.output(self.dropout(last_hidden)).squeeze(-1)


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def safe_divide(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return 0.0
    return float(numerator / denominator)


def safe_auc(y_true: np.ndarray, probabilities: np.ndarray) -> float:
    if len(np.unique(y_true)) < 2:
        return math.nan
    return float(roc_auc_score(y_true, probabilities))


def is_list_column(series: pd.Series) -> bool:
    non_null = series.dropna()
    if non_null.empty:
        return False
    sample = str(non_null.iloc[0]).strip()
    return sample.startswith("[") and sample.endswith("]")


def parse_list_value(value) -> list[float]:
    if isinstance(value, list):
        parsed = value
    elif pd.isna(value):
        parsed = []
    else:
        parsed = ast.literal_eval(str(value))

    if not isinstance(parsed, (list, tuple)):
        raise ValueError(f"expected a list-like value, got {value!r}")

    return [float(item) for item in parsed]


def expand_list_column(series: pd.Series, column_name: str) -> pd.DataFrame:
    parsed_values = [parse_list_value(value) for value in series]
    width = max((len(value) for value in parsed_values), default=0)

    data = np.zeros((len(parsed_values), width), dtype=float)
    for row_index, values in enumerate(parsed_values):
        for column_index, value in enumerate(values):
            data[row_index, column_index] = value

    columns = [f"{column_name}_{index}" for index in range(width)]
    return pd.DataFrame(data, columns=columns, index=series.index)


def load_symbol_dataset(csv_path: Path) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    raw_data = pd.read_csv(csv_path)
    if "label" not in raw_data.columns:
        raise ValueError(f"{csv_path} does not contain a label column")
    if "date" not in raw_data.columns:
        raise ValueError(f"{csv_path} does not contain a date column")

    labels = pd.to_numeric(raw_data["label"], errors="coerce")
    dates = pd.to_datetime(raw_data["date"], utc=True, errors="coerce")
    valid_rows = labels.isin([0, 1]) & dates.notna()

    raw_data = raw_data.loc[valid_rows].reset_index(drop=True)
    labels = labels.loc[valid_rows].astype(int).reset_index(drop=True)
    dates = dates.loc[valid_rows].dt.tz_convert(None).dt.normalize().reset_index(drop=True)

    feature_parts = []
    feature_data = raw_data.drop(columns=[column for column in DROP_COLUMNS if column in raw_data.columns])

    for column in feature_data.columns:
        series = feature_data[column]
        if is_list_column(series):
            feature_parts.append(expand_list_column(series, column))
            continue

        converted = pd.to_numeric(series, errors="coerce")
        if converted.isna().all() and series.notna().any():
            raise ValueError(f"non-numeric feature column after preprocessing: {column}")
        feature_parts.append(converted.rename(column).to_frame())

    if not feature_parts:
        raise ValueError("no feature columns found")

    features = pd.concat(feature_parts, axis=1)
    features = features.replace([np.inf, -np.inf], np.nan)

    return features.reset_index(drop=True), labels, dates


def make_sequences(features: np.ndarray, labels: np.ndarray, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    sequence_count = len(features) - lookback + 1
    if sequence_count <= 0:
        return np.empty((0, lookback, features.shape[1])), np.empty((0,), dtype=np.float32)

    x_sequences = np.stack([
        features[index: index + lookback]
        for index in range(sequence_count)
    ]).astype(np.float32)
    y_sequences = labels[lookback - 1:].astype(np.float32)
    return x_sequences, y_sequences


def split_sequence_counts(sequence_count: int) -> tuple[int, int, int]:
    train_count = int(sequence_count * 0.70)
    val_count = int(sequence_count * 0.15)
    test_count = sequence_count - train_count - val_count
    return train_count, val_count, test_count


def make_loader(
    x_values: np.ndarray,
    y_values: np.ndarray,
    batch_size: int,
    shuffle: bool,
) -> DataLoader:
    dataset = TensorDataset(
        torch.tensor(x_values, dtype=torch.float32),
        torch.tensor(y_values, dtype=torch.float32),
    )
    return DataLoader(dataset, batch_size=batch_size, shuffle=shuffle)


def evaluate_model(
    model: nn.Module,
    loader: DataLoader,
    criterion: nn.Module,
    device: torch.device,
) -> dict:
    model.eval()
    losses = []
    probabilities = []
    targets = []

    with torch.no_grad():
        for x_batch, y_batch in loader:
            x_batch = x_batch.to(device)
            y_batch = y_batch.to(device)
            logits = model(x_batch)
            loss = criterion(logits, y_batch)
            losses.append(float(loss.item()) * len(y_batch))
            probabilities.append(torch.sigmoid(logits).cpu().numpy())
            targets.append(y_batch.cpu().numpy())

    if not targets:
        return {
            "loss": math.nan,
            "auc": math.nan,
            "accuracy": math.nan,
            "precision": math.nan,
            "recall": math.nan,
            "f1": math.nan,
            "probabilities": np.array([]),
            "targets": np.array([]),
        }

    y_true = np.concatenate(targets).astype(int)
    y_prob = np.concatenate(probabilities)
    y_pred = (y_prob >= 0.5).astype(int)

    return {
        "loss": safe_divide(sum(losses), len(y_true)),
        "auc": safe_auc(y_true, y_prob),
        "accuracy": float(accuracy_score(y_true, y_pred)),
        "precision": float(precision_score(y_true, y_pred, zero_division=0)),
        "recall": float(recall_score(y_true, y_pred, zero_division=0)),
        "f1": float(f1_score(y_true, y_pred, zero_division=0)),
        "probabilities": y_prob,
        "targets": y_true,
    }


def score_validation(metrics: dict, selection_metric: str) -> float:
    if selection_metric == "val_loss":
        return -float(metrics["loss"])

    value = metrics.get(selection_metric.replace("val_", ""), math.nan)
    if value is None or math.isnan(value):
        return -float(metrics["loss"])
    return float(value)


def threshold_metrics(y_true: np.ndarray, probabilities: np.ndarray, thresholds: list[float]) -> pd.DataFrame:
    rows = []
    actual_positive = int(y_true.sum())
    total = len(y_true)

    for threshold in thresholds:
        predicted = probabilities >= threshold
        predicted_positive = int(predicted.sum())
        true_positive = int(((y_true == 1) & predicted).sum())
        false_positive = int(((y_true == 0) & predicted).sum())
        false_negative = int(((y_true == 1) & ~predicted).sum())
        true_negative = int(((y_true == 0) & ~predicted).sum())

        precision = safe_divide(true_positive, predicted_positive)
        recall = safe_divide(true_positive, actual_positive)
        f1 = safe_divide(2 * precision * recall, precision + recall)
        accuracy = safe_divide(true_positive + true_negative, total)

        rows.append({
            "threshold": round(float(threshold), 4),
            "test_rows": total,
            "predicted_positive": predicted_positive,
            "actual_positive": actual_positive,
            "true_positive": true_positive,
            "false_positive": false_positive,
            "false_negative": false_negative,
            "true_negative": true_negative,
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "accuracy": accuracy,
            "predicted_positive_pct": safe_divide(predicted_positive, total) * 100,
        })

    return pd.DataFrame(rows)


def save_artifacts(
    artifact_dir: Path,
    model: nn.Module,
    model_config: dict,
    scaler: StandardScaler,
    fill_values: pd.Series,
    feature_columns: list[str],
    metrics: dict,
    threshold_report: pd.DataFrame,
    predictions: pd.DataFrame,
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

    clean_metrics = {
        key: value
        for key, value in metrics.items()
        if not isinstance(value, np.ndarray)
    }
    with open(artifact_dir / "metrics.json", "w", encoding="utf-8") as file:
        json.dump(clean_metrics, file, indent=2)

    threshold_report.to_csv(artifact_dir / "threshold_metrics.csv", index=False)
    predictions.to_csv(artifact_dir / "test_predictions.csv", index=False)


def train_symbol_model(
    csv_path: Path,
    artifact_dir: Path,
    lookback: int,
    epochs: int,
    batch_size: int,
    hidden_size: int,
    num_layers: int,
    dropout: float,
    learning_rate: float,
    weight_decay: float,
    selection_metric: str,
    positive_weight_multiplier: float,
    thresholds: list[float],
    device: torch.device,
    save_model: bool,
) -> dict:
    symbol = csv_path.stem.upper()
    features, labels, dates = load_symbol_dataset(csv_path)
    sequence_count = len(features) - lookback + 1
    train_count, val_count, test_count = split_sequence_counts(sequence_count)

    if min(train_count, val_count, test_count) <= 0:
        return {
            "symbol": symbol,
            "status": "skipped",
            "message": f"not enough rows for lookback={lookback} and 70/15/15 split",
        }

    train_last_row = lookback + train_count - 2
    fill_values = features.iloc[: train_last_row + 1].median().fillna(0)
    features = features.fillna(fill_values).fillna(0)

    scaler = StandardScaler()
    scaler.fit(features.iloc[: train_last_row + 1])
    scaled_features = scaler.transform(features).astype(np.float32)

    x_sequences, y_sequences = make_sequences(scaled_features, labels.to_numpy(), lookback)
    target_dates = dates.iloc[lookback - 1:].reset_index(drop=True)

    train_end = train_count
    val_end = train_count + val_count

    x_train, y_train = x_sequences[:train_end], y_sequences[:train_end]
    x_val, y_val = x_sequences[train_end:val_end], y_sequences[train_end:val_end]
    x_test, y_test = x_sequences[val_end:], y_sequences[val_end:]
    test_dates = target_dates.iloc[val_end:].reset_index(drop=True)

    train_loader = make_loader(x_train, y_train, batch_size=batch_size, shuffle=True)
    val_loader = make_loader(x_val, y_val, batch_size=batch_size, shuffle=False)
    test_loader = make_loader(x_test, y_test, batch_size=batch_size, shuffle=False)

    positive_count = float(y_train.sum())
    negative_count = float(len(y_train) - positive_count)
    if positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")

    if positive_count == 0 or negative_count == 0:
        base_pos_weight = 1.0
    else:
        base_pos_weight = negative_count / positive_count

    pos_weight_value = base_pos_weight * positive_weight_multiplier
    pos_weight = torch.tensor(pos_weight_value, dtype=torch.float32, device=device)

    model_config = {
        "input_size": x_sequences.shape[2],
        "hidden_size": hidden_size,
        "num_layers": num_layers,
        "dropout": dropout,
        "lookback": lookback,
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

    for epoch in range(1, epochs + 1):
        model.train()
        for x_batch, y_batch in train_loader:
            x_batch = x_batch.to(device)
            y_batch = y_batch.to(device)

            optimizer.zero_grad()
            logits = model(x_batch)
            loss = criterion(logits, y_batch)
            loss.backward()
            optimizer.step()

        val_metrics = evaluate_model(model, val_loader, criterion, device)
        val_score = score_validation(val_metrics, selection_metric)
        history.append({
            "epoch": epoch,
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
    thresholds_report = threshold_metrics(test_metrics["targets"], test_metrics["probabilities"], thresholds)

    predictions = pd.DataFrame({
        "date": test_dates.dt.strftime("%Y-%m-%d"),
        "label": test_metrics["targets"].astype(int),
        "probability": test_metrics["probabilities"],
    })

    metrics = {
        "symbol": symbol,
        "status": "trained",
        "rows": int(len(features)),
        "sequences": int(sequence_count),
        "train_sequences": int(train_count),
        "val_sequences": int(val_count),
        "test_sequences": int(test_count),
        "train_positive_pct": safe_divide(float(y_train.sum()), len(y_train)) * 100,
        "val_positive_pct": safe_divide(float(y_val.sum()), len(y_val)) * 100,
        "test_positive_pct": safe_divide(float(y_test.sum()), len(y_test)) * 100,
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
            feature_columns=list(features.columns),
            metrics={**metrics, "history": history},
            threshold_report=thresholds_report,
            predictions=predictions,
        )

    return {
        **metrics,
        "status": "trained",
        "artifact_dir": str(artifact_dir),
        "threshold_metrics": thresholds_report,
    }


def find_symbol_csvs(data_dir: Path, symbols: list[str] | None) -> list[Path]:
    if symbols:
        requested = [symbol.strip().upper() for symbol in symbols if symbol.strip()]
        return [data_dir / f"{symbol}.csv" for symbol in requested if (data_dir / f"{symbol}.csv").exists()]

    return sorted(data_dir.glob("*.csv"), key=lambda path: path.stem.upper())


def make_thresholds(start: float, stop: float, step: float) -> list[float]:
    values = []
    value = start
    while value < stop - 1e-12:
        values.append(round(value, 4))
        value += step
    return values


def print_symbol_report(result: dict) -> None:
    if result["status"] != "trained":
        print(f"{result['symbol']}: {result['status']} - {result.get('message', '')}")
        return

    print()
    print("=" * 96)
    print(
        f"{result['symbol']} | best_epoch={result['best_epoch']} | "
        f"val_auc={result['best_val_auc']:.4f} | test_auc={result['test_auc']:.4f} | "
        f"test_pos={result['test_positive_pct']:.2f}% | "
        f"pos_weight={result['pos_weight_used']:.2f}"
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


def save_run_summaries(output_dir: Path, results: list[dict]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    summary_rows = []
    threshold_rows = []
    for result in results:
        summary_rows.append({
            key: value
            for key, value in result.items()
            if key != "threshold_metrics"
        })

        if result.get("status") == "trained":
            threshold_frame = result["threshold_metrics"].copy()
            threshold_frame.insert(0, "symbol", result["symbol"])
            threshold_rows.append(threshold_frame)

    pd.DataFrame(summary_rows).to_csv(output_dir / "summary.csv", index=False)
    if threshold_rows:
        pd.concat(threshold_rows, ignore_index=True).to_csv(output_dir / "threshold_metrics_all.csv", index=False)


def train_lstm_per_symbol(
    data_dir: str | Path,
    output_root: str | Path = "model_artifacts/lstm_per_symbol",
    symbols: list[str] | None = None,
    lookback: int = 30,
    epochs: int = 30,
    batch_size: int = 64,
    hidden_size: int = 64,
    num_layers: int = 1,
    dropout: float = 0.2,
    learning_rate: float = 1e-3,
    weight_decay: float = 1e-4,
    selection_metric: str = "val_auc",
    positive_weight_multiplier: float = 1.0,
    threshold_start: float = 0.5,
    threshold_stop: float = 1.0,
    threshold_step: float = 0.05,
    seed: int = 42,
    cpu: bool = False,
    save_model: bool = True,
) -> list[dict]:
    set_seed(seed)

    data_dir = Path(data_dir)
    dataset_name = data_dir.name
    run_output_dir = Path(output_root) / dataset_name
    csv_paths = find_symbol_csvs(data_dir, symbols)
    thresholds = make_thresholds(threshold_start, threshold_stop, threshold_step)
    device = torch.device("cpu" if cpu or not torch.cuda.is_available() else "cuda")

    if not csv_paths:
        print(f"No CSV files found in {data_dir}")
        return []

    print(f"Dataset: {data_dir}")
    print(f"Symbols: {len(csv_paths)}")
    print(f"Device: {device}")
    print(f"Output: {run_output_dir}")

    results = []
    for csv_path in tqdm(csv_paths, desc="symbols", unit="symbol"):
        symbol = csv_path.stem.upper()
        artifact_dir = run_output_dir / symbol
        try:
            result = train_symbol_model(
                csv_path=csv_path,
                artifact_dir=artifact_dir,
                lookback=lookback,
                epochs=epochs,
                batch_size=batch_size,
                hidden_size=hidden_size,
                num_layers=num_layers,
                dropout=dropout,
                learning_rate=learning_rate,
                weight_decay=weight_decay,
                selection_metric=selection_metric,
                positive_weight_multiplier=positive_weight_multiplier,
                thresholds=thresholds,
                device=device,
                save_model=save_model,
            )
        except Exception as exc:
            result = {
                "symbol": symbol,
                "status": "failed",
                "message": f"{type(exc).__name__}: {exc}",
            }

        results.append(result)

    save_run_summaries(run_output_dir, results)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Train one LSTM model per labeled symbol CSV.")
    parser.add_argument("--data-dir", required=True, help="Folder like labeled_data/tp_2_sl_1.")
    parser.add_argument("--output-root", default="model_artifacts/lstm_per_symbol")
    parser.add_argument("--symbols", nargs="*", help="Optional symbols to train, e.g. --symbols AAPL MSFT.")
    parser.add_argument("--lookback", type=int, default=30, help="Number of past rows per LSTM sequence.")
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=64)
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
        help="Multiply the automatic positive-class loss weight. Try 1.5 or 2.0 to favor label 1 more.",
    )
    parser.add_argument("--threshold-start", type=float, default=0.5)
    parser.add_argument("--threshold-stop", type=float, default=1.0)
    parser.add_argument("--threshold-step", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cpu", action="store_true", help="Force CPU even if CUDA is available.")
    parser.add_argument("--no-save-model", action="store_true", help="Do not save model artifacts.")
    args = parser.parse_args()

    results = train_lstm_per_symbol(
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
        threshold_start=args.threshold_start,
        threshold_stop=args.threshold_stop,
        threshold_step=args.threshold_step,
        seed=args.seed,
        cpu=args.cpu,
        save_model=not args.no_save_model,
    )

    trained = [result for result in results if result.get("status") == "trained"]
    failed = [result for result in results if result.get("status") != "trained"]

    print()
    print("Summary")
    print("-" * 96)
    print(f"trained: {len(trained)}")
    print(f"failed/skipped: {len(failed)}")

    for result in failed:
        print_symbol_report(result)

    for result in trained:
        print_symbol_report(result)


if __name__ == "__main__":
    main()
