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


class MLPClassifier(nn.Module):
    def __init__(self, input_size: int, hidden_sizes: list[int], dropout: float) -> None:
        super().__init__()
        layers = []
        previous_size = input_size

        for hidden_size in hidden_sizes:
            layers.extend([
                nn.Linear(previous_size, hidden_size),
                nn.BatchNorm1d(hidden_size),
                nn.ReLU(),
                nn.Dropout(dropout),
            ])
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
        raise ValueError(f"expected list-like value, got {value!r}")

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


def load_labeled_parquet(data_path: Path) -> pd.DataFrame:
    data = pd.read_parquet(data_path)
    required_columns = {"symbol", "date", "label"}
    missing = required_columns - set(data.columns)
    if missing:
        raise ValueError(f"{data_path} is missing required columns: {sorted(missing)}")

    data = data.copy()
    data["symbol"] = data["symbol"].astype(str).str.upper()
    data["date"] = pd.to_datetime(data["date"], utc=True, errors="coerce")
    data["label"] = pd.to_numeric(data["label"], errors="coerce")
    data = data[data["date"].notna() & data["label"].isin([0, 1])].copy()
    data["label"] = data["label"].astype(int)
    data = data.sort_values(["symbol", "date"]).reset_index(drop=True)
    return data


def build_split_masks(data: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[dict]]:
    train_mask = np.zeros(len(data), dtype=bool)
    val_mask = np.zeros(len(data), dtype=bool)
    test_mask = np.zeros(len(data), dtype=bool)
    skipped_symbols = []

    for symbol, symbol_indices in data.groupby("symbol", sort=False).groups.items():
        indices = np.array(list(symbol_indices), dtype=int)
        total = len(indices)
        train_count = int(total * 0.70)
        val_count = int(total * 0.15)
        test_count = total - train_count - val_count

        if min(train_count, val_count, test_count) <= 0:
            skipped_symbols.append({
                "symbol": symbol,
                "rows": total,
                "reason": "not enough rows for 70/15/15 split",
            })
            continue

        train_mask[indices[:train_count]] = True
        val_mask[indices[train_count: train_count + val_count]] = True
        test_mask[indices[train_count + val_count:]] = True

    usable_mask = train_mask | val_mask | test_mask
    if not usable_mask.all():
        train_mask = train_mask[usable_mask]
        val_mask = val_mask[usable_mask]
        test_mask = test_mask[usable_mask]

    return train_mask, val_mask, test_mask, skipped_symbols


def preprocess_features(
    data: pd.DataFrame,
    include_symbol_one_hot: bool,
) -> pd.DataFrame:
    feature_data = data.drop(columns=[column for column in DROP_COLUMNS if column in data.columns])
    feature_parts = []

    for column in feature_data.columns:
        series = feature_data[column]
        if is_list_column(series):
            feature_parts.append(expand_list_column(series, column))
            continue

        converted = pd.to_numeric(series, errors="coerce")
        if converted.isna().all() and series.notna().any():
            raise ValueError(f"non-numeric feature column after preprocessing: {column}")
        feature_parts.append(converted.rename(column).to_frame())

    if include_symbol_one_hot:
        symbol_dummies = pd.get_dummies(data["symbol"], prefix="symbol", dtype=float)
        feature_parts.append(symbol_dummies)

    if not feature_parts:
        raise ValueError("no feature columns found")

    features = pd.concat(feature_parts, axis=1)
    return features.replace([np.inf, -np.inf], np.nan).reset_index(drop=True)


def make_loader(x_values: np.ndarray, y_values: np.ndarray, batch_size: int, shuffle: bool) -> DataLoader:
    dataset = TensorDataset(
        torch.tensor(x_values, dtype=torch.float32),
        torch.tensor(y_values, dtype=torch.float32),
    )
    return DataLoader(dataset, batch_size=batch_size, shuffle=shuffle)


def evaluate_model(model: nn.Module, loader: DataLoader, criterion: nn.Module, device: torch.device) -> dict:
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

    metric_name = selection_metric.replace("val_", "")
    value = metrics.get(metric_name, math.nan)
    if value is None or math.isnan(value):
        return -float(metrics["loss"])
    return float(value)


def make_thresholds(start: float, stop: float, step: float) -> list[float]:
    values = []
    value = start
    while value < stop - 1e-12:
        values.append(round(value, 4))
        value += step
    return values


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
    predictions.to_parquet(artifact_dir / "test_predictions.parquet", index=False)
    pd.DataFrame(skipped_symbols).to_csv(artifact_dir / "skipped_symbols.csv", index=False)


def train_mlp_on_parquet(
    data_path: str | Path,
    output_root: str | Path = "model_artifacts/mlp_general",
    hidden_sizes: list[int] | None = None,
    dropout: float = 0.25,
    epochs: int = 30,
    batch_size: int = 2048,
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
    if hidden_sizes is None:
        hidden_sizes = [256, 128, 64]
    if positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")

    set_seed(seed)

    data_path = Path(data_path)
    artifact_dir = Path(output_root) / data_path.stem
    device = torch.device("cpu" if cpu or not torch.cuda.is_available() else "cuda")
    thresholds = make_thresholds(threshold_start, threshold_stop, threshold_step)

    print()
    print(f"Dataset: {data_path}")
    print(f"Device: {device}")
    print(f"Output: {artifact_dir}")

    data = load_labeled_parquet(data_path)
    train_mask, val_mask, test_mask, skipped_symbols = build_split_masks(data)
    usable_mask = train_mask | val_mask | test_mask
    data = data.loc[usable_mask].reset_index(drop=True)
    train_mask, val_mask, test_mask, _ = build_split_masks(data)

    features = preprocess_features(data, include_symbol_one_hot=include_symbol_one_hot)
    labels = data["label"].to_numpy(dtype=np.float32)

    fill_values = features.loc[train_mask].median().fillna(0)
    features = features.fillna(fill_values).fillna(0)

    scaler = StandardScaler()
    scaler.fit(features.loc[train_mask])
    scaled_features = scaler.transform(features).astype(np.float32)

    x_train = scaled_features[train_mask]
    y_train = labels[train_mask]
    x_val = scaled_features[val_mask]
    y_val = labels[val_mask]
    x_test = scaled_features[test_mask]
    y_test = labels[test_mask]
    test_meta = data.loc[test_mask, ["symbol", "date"]].reset_index(drop=True)

    positive_count = float(y_train.sum())
    negative_count = float(len(y_train) - positive_count)
    if positive_count == 0 or negative_count == 0:
        base_pos_weight = 1.0
    else:
        base_pos_weight = negative_count / positive_count
    pos_weight_value = base_pos_weight * positive_weight_multiplier
    pos_weight = torch.tensor(pos_weight_value, dtype=torch.float32, device=device)

    train_loader = make_loader(x_train, y_train, batch_size=batch_size, shuffle=True)
    val_loader = make_loader(x_val, y_val, batch_size=batch_size, shuffle=False)
    test_loader = make_loader(x_test, y_test, batch_size=batch_size, shuffle=False)

    model_config = {
        "input_size": x_train.shape[1],
        "hidden_sizes": hidden_sizes,
        "dropout": dropout,
        "include_symbol_one_hot": include_symbol_one_hot,
    }
    model = MLPClassifier(
        input_size=x_train.shape[1],
        hidden_sizes=hidden_sizes,
        dropout=dropout,
    ).to(device)

    criterion = nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    optimizer = torch.optim.AdamW(model.parameters(), lr=learning_rate, weight_decay=weight_decay)

    print(f"Rows: {len(data)}")
    print(f"Symbols: {data['symbol'].nunique()}")
    print(f"Features: {x_train.shape[1]}")
    print(f"Train/Val/Test rows: {len(y_train)}/{len(y_val)}/{len(y_test)}")
    print(
        f"Positive rates: train={safe_divide(float(y_train.sum()), len(y_train)) * 100:.2f}% "
        f"val={safe_divide(float(y_val.sum()), len(y_val)) * 100:.2f}% "
        f"test={safe_divide(float(y_test.sum()), len(y_test)) * 100:.2f}%"
    )
    print(f"pos_weight: {pos_weight_value:.4f}")

    best_score = -math.inf
    best_state = deepcopy(model.state_dict())
    best_epoch = 0
    best_val_metrics = None
    history = []

    for epoch in tqdm(range(1, epochs + 1), desc=f"epochs {data_path.stem}", unit="epoch"):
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
        train_loss = safe_divide(sum(train_losses), len(y_train))
        val_score = score_validation(val_metrics, selection_metric)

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

    predictions = test_meta.copy()
    predictions["date"] = predictions["date"].dt.strftime("%Y-%m-%d")
    predictions["label"] = test_metrics["targets"].astype(int)
    predictions["probability"] = test_metrics["probabilities"]

    metrics = {
        "status": "trained",
        "dataset": data_path.stem,
        "rows": int(len(data)),
        "symbols": int(data["symbol"].nunique()),
        "features": int(x_train.shape[1]),
        "skipped_symbols": int(len(skipped_symbols)),
        "train_rows": int(len(y_train)),
        "val_rows": int(len(y_val)),
        "test_rows": int(len(y_test)),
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
    }


def print_model_report(result: dict) -> None:
    print()
    print("=" * 96)
    print(
        f"{result['dataset']} | best_epoch={result['best_epoch']} | "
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


def main() -> None:
    parser = argparse.ArgumentParser(description="Train general MLP model(s) on all-data labeled parquet files.")
    parser.add_argument("--data-paths", nargs="+", required=True, help="Labeled parquet paths.")
    parser.add_argument("--output-root", default="model_artifacts/mlp_general")
    parser.add_argument("--hidden-sizes", nargs="+", type=int, default=[256, 128, 64])
    parser.add_argument("--dropout", type=float, default=0.25)
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--batch-size", type=int, default=2048)
    parser.add_argument("--learning-rate", type=float, default=1e-3)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--selection-metric", choices=["val_auc", "val_f1", "val_loss"], default="val_auc")
    parser.add_argument("--positive-weight-multiplier", type=float, default=1.0)
    parser.add_argument("--include-symbol-one-hot", action="store_true")
    parser.add_argument("--threshold-start", type=float, default=0.5)
    parser.add_argument("--threshold-stop", type=float, default=1.0)
    parser.add_argument("--threshold-step", type=float, default=0.05)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--no-save-model", action="store_true")
    args = parser.parse_args()

    results = []
    for data_path in args.data_paths:
        result = train_mlp_on_parquet(
            data_path=data_path,
            output_root=args.output_root,
            hidden_sizes=args.hidden_sizes,
            dropout=args.dropout,
            epochs=args.epochs,
            batch_size=args.batch_size,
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
        results.append(result)
        print_model_report(result)

    summary = pd.DataFrame([
        {key: value for key, value in result.items() if key != "threshold_metrics"}
        for result in results
    ])
    output_root = Path(args.output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    summary.to_csv(output_root / "summary.csv", index=False)


if __name__ == "__main__":
    main()
