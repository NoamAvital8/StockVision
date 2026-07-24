from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import asdict
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import torch
import xgboost as xgb
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from torch import nn
from tqdm import tqdm

import train_mlp_large_intraday as common
from train_cnn_large_intraday import TemporalCNNClassifier
from train_gru_large_intraday import TemporalGRUClassifier
from train_linear_large_intraday import LinearLogisticClassifier


BASE_MODELS = ("mlp", "cnn", "xgboost", "gru", "linear")
DEFAULT_MODEL_ROOTS = {
    "mlp": Path("model_artifacts/intraday_220stocks_mlp"),
    "cnn": Path("model_artifacts/intraday_220stocks_cnn"),
    "xgboost": Path("model_artifacts/intraday_220stocks_xgboost"),
    "gru": Path("model_artifacts/intraday_220stocks_gru"),
    "linear": Path("model_artifacts/intraday_220stocks_linear"),
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate aligned validation/test scores from five frozen intraday "
            "models, then fit a chronological linear logistic stack."
        )
    )
    parser.add_argument(
        "--data-paths",
        nargs="+",
        type=Path,
        default=common.DEFAULT_DATA_PATHS,
    )
    parser.add_argument(
        "--model-artifacts-root",
        type=Path,
        default=Path("model_artifacts"),
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("model_artifacts/intraday_220stocks_linear_meta"),
    )
    parser.add_argument("--batch-size", type=int, default=4096)
    parser.add_argument("--scan-batch-rows", type=int, default=32768)
    parser.add_argument("--meta-fit-fraction", type=float, default=0.70)
    parser.add_argument("--regularization-c", type=float, default=1.0)
    parser.add_argument("--threshold-start", type=float, default=0.50)
    parser.add_argument("--threshold-stop", type=float, default=1.0)
    parser.add_argument("--threshold-step", type=float, default=0.05)
    parser.add_argument("--cpu", action="store_true")
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if args.batch_size <= 0 or args.scan_batch_rows < args.batch_size:
        raise ValueError("scan_batch_rows must be at least batch_size")
    if not 0 < args.meta_fit_fraction < 1:
        raise ValueError("meta_fit_fraction must be between 0 and 1")
    if args.regularization_c <= 0:
        raise ValueError("regularization_c must be greater than 0")


def model_roots(root: Path) -> dict[str, Path]:
    return {
        name: root / DEFAULT_MODEL_ROOTS[name].name
        for name in BASE_MODELS
    }


def load_preprocessing(path: Path) -> common.PreprocessingState:
    with path.open("r", encoding="utf-8") as file:
        value = json.load(file)
    return common.PreprocessingState(
        feature_columns=list(value["feature_columns"]),
        mean=np.asarray(value["mean"], dtype=np.float32),
        scale=np.asarray(value["scale"], dtype=np.float32),
        clip_z=float(value["clip_z"]),
        nonfinite_values=int(value["nonfinite_training_values"]),
        fitted_on=str(value["fitted_on"]),
    )


def build_torch_model(name: str, config: dict) -> nn.Module:
    if name == "mlp":
        return common.StreamingMLP(
            input_size=int(config["input_size"]),
            hidden_sizes=list(config["hidden_sizes"]),
            dropout=float(config["dropout"]),
        )
    if name == "linear":
        return LinearLogisticClassifier(int(config["input_size"]))
    if name == "cnn":
        return TemporalCNNClassifier(
            input_size=int(config["input_size"]),
            temporal_indices=list(config["temporal_indices"]),
            static_indices=list(config["static_indices"]),
            bars=int(config["bars"]),
            temporal_channels=len(config["temporal_channel_names"]),
            conv_channels=list(config["conv_channels"]),
            kernel_size=int(config["kernel_size"]),
            pool_output_size=int(config["pool_output_size"]),
            static_hidden_size=int(config["static_hidden_size"]),
            head_hidden_sizes=list(config["head_hidden_sizes"]),
            dropout=float(config["dropout"]),
        )
    if name == "gru":
        return TemporalGRUClassifier(
            input_size=int(config["input_size"]),
            temporal_indices=list(config["temporal_indices"]),
            static_indices=list(config["static_indices"]),
            bars=int(config["bars"]),
            temporal_channels=len(config["temporal_channel_names"]),
            gru_hidden_size=int(config["gru_hidden_size"]),
            gru_layers=int(config["gru_layers"]),
            static_hidden_size=int(config["static_hidden_size"]),
            head_hidden_sizes=list(config["head_hidden_sizes"]),
            dropout=float(config["dropout"]),
        )
    raise ValueError(f"unsupported torch model: {name}")


def load_models(
    dataset: str,
    roots: dict[str, Path],
    device: torch.device,
) -> tuple[
    dict[str, nn.Module],
    xgb.Booster,
    common.PreprocessingState,
    common.PreprocessingState,
    common.SplitPlan,
]:
    torch_models: dict[str, nn.Module] = {}
    feature_columns: list[str] | None = None
    split_plan: dict | None = None

    for name in ("mlp", "cnn", "gru", "linear"):
        artifact_dir = roots[name] / dataset
        checkpoint = torch.load(
            artifact_dir / "model.pt",
            map_location=device,
        )
        checkpoint_features = list(checkpoint["feature_columns"])
        checkpoint_plan = dict(checkpoint["split_plan"])
        if feature_columns is None:
            feature_columns = checkpoint_features
            split_plan = checkpoint_plan
        elif checkpoint_features != feature_columns or checkpoint_plan != split_plan:
            raise ValueError(f"{name} checkpoint feature order or split does not align")

        model = build_torch_model(name, checkpoint["model_config"])
        model.load_state_dict(checkpoint["model_state_dict"])
        model.to(device)
        model.eval()
        torch_models[name] = model

    if feature_columns is None or split_plan is None:
        raise RuntimeError("no torch checkpoints loaded")

    torch_preprocessing = load_preprocessing(
        roots["mlp"] / dataset / "preprocessing.json"
    )
    if torch_preprocessing.feature_columns != feature_columns:
        raise ValueError("preprocessing feature order does not match checkpoints")

    for name in ("cnn", "gru", "linear"):
        candidate = load_preprocessing(roots[name] / dataset / "preprocessing.json")
        if (
            candidate.feature_columns != torch_preprocessing.feature_columns
            or not np.array_equal(candidate.mean, torch_preprocessing.mean)
            or not np.array_equal(candidate.scale, torch_preprocessing.scale)
            or candidate.clip_z != torch_preprocessing.clip_z
        ):
            raise ValueError(f"{name} preprocessing does not match the other models")

    xgboost_preprocessing = load_preprocessing(
        roots["xgboost"] / dataset / "preprocessing.json"
    )
    if (
        xgboost_preprocessing.feature_columns != torch_preprocessing.feature_columns
        or not np.array_equal(xgboost_preprocessing.mean, torch_preprocessing.mean)
        or not np.array_equal(xgboost_preprocessing.scale, torch_preprocessing.scale)
    ):
        raise ValueError("xgboost feature scaling does not match the torch models")
    if xgboost_preprocessing.clip_z != 0:
        raise ValueError(
            "meta inference expects the XGBoost scaler to retain unclipped values"
        )

    booster = xgb.Booster()
    booster.load_model(roots["xgboost"] / dataset / "model.ubj")
    return (
        torch_models,
        booster,
        torch_preprocessing,
        xgboost_preprocessing,
        common.SplitPlan(**split_plan),
    )


def predict_batch(
    values: np.ndarray,
    feature_columns: list[str],
    torch_models: dict[str, nn.Module],
    booster: xgb.Booster,
    device: torch.device,
    batch_size: int,
    torch_clip_z: float,
) -> np.ndarray:
    predictions = np.empty((len(values), len(BASE_MODELS)), dtype=np.float32)
    torch_columns = {name: BASE_MODELS.index(name) for name in torch_models}
    torch_values = values.copy()
    if torch_clip_z > 0:
        np.clip(
            torch_values,
            -torch_clip_z,
            torch_clip_z,
            out=torch_values,
        )

    with torch.inference_mode():
        for start in range(0, len(torch_values), batch_size):
            stop = min(start + batch_size, len(torch_values))
            inputs = torch.from_numpy(
                np.ascontiguousarray(torch_values[start:stop])
            ).to(device)
            for name, model in torch_models.items():
                predictions[start:stop, torch_columns[name]] = (
                    torch.sigmoid(model(inputs)).cpu().numpy().astype(np.float32)
                )

    matrix = xgb.DMatrix(values, feature_names=feature_columns)
    predictions[:, BASE_MODELS.index("xgboost")] = booster.predict(matrix).astype(
        np.float32
    )
    return predictions


def generate_split_scores(
    data_path: Path,
    split: str,
    plan: common.SplitPlan,
    preprocessing: common.PreprocessingState,
    torch_models: dict[str, nn.Module],
    booster: xgb.Booster,
    expected_rows: int,
    device: torch.device,
    batch_size: int,
    scan_batch_rows: int,
    torch_clip_z: float,
) -> pd.DataFrame:
    score_values = np.empty((expected_rows, len(BASE_MODELS)), dtype=np.float32)
    labels = np.empty(expected_rows, dtype=np.int8)
    symbols = np.empty(expected_rows, dtype=object)
    dates = np.empty(expected_rows, dtype=object)
    offset = 0

    progress = tqdm(
        total=expected_rows,
        desc=f"{data_path.stem} {split} base inference",
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    for features, targets, batch_symbols, batch_dates in common.iter_model_batches(
        data_path=data_path,
        split=split,
        plan=plan,
        state=preprocessing,
        batch_size=scan_batch_rows,
        scan_batch_rows=scan_batch_rows,
        shuffle=False,
        seed=0,
        include_metadata=True,
    ):
        stop = offset + len(targets)
        if stop > expected_rows:
            raise ValueError(f"{split} produced more rows than expected")

        score_values[offset:stop] = predict_batch(
            values=features,
            feature_columns=preprocessing.feature_columns,
            torch_models=torch_models,
            booster=booster,
            device=device,
            batch_size=batch_size,
            torch_clip_z=torch_clip_z,
        )
        labels[offset:stop] = targets.astype(np.int8, copy=False)
        symbols[offset:stop] = batch_symbols
        dates[offset:stop] = batch_dates
        offset = stop
        progress.update(len(targets))
    progress.close()

    if offset != expected_rows:
        raise ValueError(
            f"{split} generated {offset:,} rows, expected {expected_rows:,}"
        )
    if not np.isfinite(score_values).all():
        raise ValueError(f"{split} contains non-finite base scores")
    if not np.isin(labels, [0, 1]).all():
        raise ValueError(f"{split} contains labels other than 0/1")

    frame = pd.DataFrame(
        {
            "symbol": symbols,
            "date": dates,
            "label": labels,
        }
    )
    for index, name in enumerate(BASE_MODELS):
        frame[f"{name}_score"] = score_values[:, index]
    return frame


def validate_saved_test_predictions(
    test_frame: pd.DataFrame,
    dataset: str,
    roots: dict[str, Path],
    tolerance: float = 1e-4,
) -> dict[str, dict[str, float]]:
    result = {}
    for name in BASE_MODELS:
        path = roots[name] / dataset / "test_predictions.parquet"
        saved = pd.read_parquet(path)
        if len(saved) != len(test_frame):
            raise ValueError(f"{name} saved test row count does not align")
        if not np.array_equal(
            saved["label"].to_numpy(dtype=np.int8),
            test_frame["label"].to_numpy(dtype=np.int8),
        ):
            raise ValueError(f"{name} saved test labels do not align")
        if not np.array_equal(
            saved["symbol"].astype(str).to_numpy(),
            test_frame["symbol"].astype(str).to_numpy(),
        ):
            raise ValueError(f"{name} saved test symbols do not align")
        if not np.array_equal(
            saved["date"].astype(str).to_numpy(),
            test_frame["date"].astype(str).to_numpy(),
        ):
            raise ValueError(f"{name} saved test dates do not align")

        regenerated = test_frame[f"{name}_score"].to_numpy(dtype=np.float32)
        original = saved["probability"].to_numpy(dtype=np.float32)
        difference = np.abs(regenerated - original)
        max_difference = float(difference.max(initial=0))
        mean_difference = float(difference.mean())
        correlation = float(np.corrcoef(regenerated, original)[0, 1])
        if max_difference > tolerance:
            raise ValueError(
                f"{name} regenerated scores differ from saved test scores: "
                f"max={max_difference:.8g}, tolerance={tolerance:.8g}"
            )
        result[name] = {
            "max_absolute_difference": max_difference,
            "mean_absolute_difference": mean_difference,
            "correlation": correlation,
        }
        del saved
    return result


def metric_row(
    model_name: str,
    labels: np.ndarray,
    probabilities: np.ndarray,
) -> dict:
    loss = float(
        log_loss(
            labels,
            np.clip(probabilities.astype(np.float64), 1e-7, 1 - 1e-7),
            labels=[0, 1],
        )
    )
    return {
        "model": model_name,
        **common.classification_metrics(labels, probabilities, loss),
    }


def build_meta_model(
    validation_frame: pd.DataFrame,
    test_frame: pd.DataFrame,
    meta_fit_fraction: float,
    regularization_c: float,
    thresholds: list[float],
) -> tuple[Pipeline, dict, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    score_columns = [f"{name}_score" for name in BASE_MODELS]
    unique_dates = np.sort(validation_frame["date"].astype(str).unique())
    cutoff_index = max(
        0,
        min(len(unique_dates) - 2, int(len(unique_dates) * meta_fit_fraction) - 1),
    )
    meta_fit_end = str(unique_dates[cutoff_index])
    fit_mask = validation_frame["date"].astype(str) <= meta_fit_end
    selection_mask = ~fit_mask

    x_validation = validation_frame[score_columns].to_numpy(dtype=np.float64)
    y_validation = validation_frame["label"].to_numpy(dtype=np.int8)
    x_test = test_frame[score_columns].to_numpy(dtype=np.float64)
    y_test = test_frame["label"].to_numpy(dtype=np.int8)

    model = Pipeline(
        [
            ("scaler", StandardScaler()),
            (
                "logistic",
                LogisticRegression(
                    C=regularization_c,
                    class_weight="balanced",
                    solver="lbfgs",
                    max_iter=1000,
                    random_state=42,
                ),
            ),
        ]
    )
    model.fit(x_validation[fit_mask], y_validation[fit_mask])
    validation_probabilities = model.predict_proba(
        x_validation[selection_mask]
    )[:, 1].astype(np.float32)
    test_probabilities = model.predict_proba(x_test)[:, 1].astype(np.float32)

    validation_labels = y_validation[selection_mask]
    validation_metrics = metric_row(
        "linear_meta",
        validation_labels,
        validation_probabilities,
    )
    test_metrics = metric_row("linear_meta", y_test, test_probabilities)
    validation_thresholds = common.threshold_metrics(
        validation_labels,
        validation_probabilities,
        thresholds,
    )
    test_thresholds = common.threshold_metrics(
        y_test,
        test_probabilities,
        thresholds,
    )
    selected_validation_row = validation_thresholds.sort_values(
        ["f1", "precision", "threshold"],
        ascending=[False, False, False],
    ).iloc[0]
    selected_threshold = float(selected_validation_row["threshold"])
    selected_test_row = test_thresholds[
        test_thresholds["threshold"] == selected_threshold
    ].iloc[0]

    scaler = model.named_steps["scaler"]
    logistic = model.named_steps["logistic"]
    standardized_coefficients = logistic.coef_[0]
    raw_coefficients = standardized_coefficients / scaler.scale_
    raw_intercept = float(
        logistic.intercept_[0]
        - np.sum(standardized_coefficients * scaler.mean_ / scaler.scale_)
    )
    coefficient_report = pd.DataFrame(
        {
            "base_model": BASE_MODELS,
            "standardized_coefficient": standardized_coefficients,
            "raw_score_coefficient": raw_coefficients,
        }
    ).sort_values("standardized_coefficient", ascending=False)

    test_frame = test_frame.copy()
    test_frame["meta_score"] = test_probabilities
    comparison_rows = [
        metric_row(
            name,
            y_test,
            test_frame[f"{name}_score"].to_numpy(dtype=np.float32),
        )
        for name in BASE_MODELS
    ]
    comparison_rows.append(test_metrics)
    comparison = pd.DataFrame(comparison_rows).sort_values(
        "pr_auc",
        ascending=False,
    )

    meta_details = {
        "architecture": "standardized_l2_logistic_stack",
        "base_models": list(BASE_MODELS),
        "regularization_c": regularization_c,
        "class_weight": "balanced",
        "meta_fit_fraction_of_original_validation": meta_fit_fraction,
        "meta_fit_end": meta_fit_end,
        "meta_fit_rows": int(fit_mask.sum()),
        "meta_selection_rows": int(selection_mask.sum()),
        "meta_fit_positive_pct": float(y_validation[fit_mask].mean() * 100),
        "meta_selection_positive_pct": float(validation_labels.mean() * 100),
        "test_rows": len(test_frame),
        "test_positive_pct": float(y_test.mean() * 100),
        "validation_selection_metrics": {
            key: value
            for key, value in validation_metrics.items()
            if key != "model"
        },
        "test_metrics": {
            key: value for key, value in test_metrics.items() if key != "model"
        },
        "validation_selected_threshold": selected_threshold,
        "test_at_validation_selected_threshold": selected_test_row.to_dict(),
        "standardized_intercept": float(logistic.intercept_[0]),
        "raw_score_intercept": raw_intercept,
        "standardized_coefficients": {
            name: float(value)
            for name, value in zip(BASE_MODELS, standardized_coefficients)
        },
        "raw_score_coefficients": {
            name: float(value)
            for name, value in zip(BASE_MODELS, raw_coefficients)
        },
        "weighted_scores_are_calibrated_probabilities": False,
    }
    return (
        model,
        meta_details,
        coefficient_report,
        comparison,
        test_frame,
    )


def main() -> None:
    args = parse_args()
    validate_args(args)
    device = torch.device("cpu" if args.cpu or not torch.cuda.is_available() else "cuda")
    roots = model_roots(args.model_artifacts_root)
    thresholds = common.make_thresholds(
        args.threshold_start,
        args.threshold_stop,
        args.threshold_step,
    )
    args.output_root.mkdir(parents=True, exist_ok=True)

    print("Linear meta-model over MLP, CNN, XGBoost, GRU, and linear scores")
    print("-" * 110)
    print(f"Device for frozen torch models: {device}")
    print(f"Datasets: {len(args.data_paths)}")
    print(f"Output: {args.output_root.resolve()}")

    overall_start = time.perf_counter()
    summaries = []
    for dataset_index, data_path in enumerate(args.data_paths, start=1):
        dataset = data_path.stem
        artifact_dir = args.output_root / dataset
        artifact_dir.mkdir(parents=True, exist_ok=True)
        print()
        print("=" * 110)
        print(f"DATASET {dataset_index}/{len(args.data_paths)}: {dataset}")

        (
            torch_models,
            booster,
            torch_preprocessing,
            xgboost_preprocessing,
            plan,
        ) = load_models(dataset, roots, device)
        with (roots["mlp"] / dataset / "metrics.json").open(
            "r",
            encoding="utf-8",
        ) as file:
            reference_metrics = json.load(file)
        split_rows = reference_metrics["split_rows"]

        validation_frame = generate_split_scores(
            data_path=data_path,
            split="val",
            plan=plan,
            preprocessing=xgboost_preprocessing,
            torch_models=torch_models,
            booster=booster,
            expected_rows=int(split_rows["val"]),
            device=device,
            batch_size=args.batch_size,
            scan_batch_rows=args.scan_batch_rows,
            torch_clip_z=torch_preprocessing.clip_z,
        )
        test_frame = generate_split_scores(
            data_path=data_path,
            split="test",
            plan=plan,
            preprocessing=xgboost_preprocessing,
            torch_models=torch_models,
            booster=booster,
            expected_rows=int(split_rows["test"]),
            device=device,
            batch_size=args.batch_size,
            scan_batch_rows=args.scan_batch_rows,
            torch_clip_z=torch_preprocessing.clip_z,
        )
        alignment = validate_saved_test_predictions(
            test_frame=test_frame,
            dataset=dataset,
            roots=roots,
        )
        print("Saved test prediction alignment verified for all five base models.")

        (
            meta_model,
            meta_details,
            coefficients,
            comparison,
            test_with_meta,
        ) = build_meta_model(
            validation_frame=validation_frame,
            test_frame=test_frame,
            meta_fit_fraction=args.meta_fit_fraction,
            regularization_c=args.regularization_c,
            thresholds=thresholds,
        )
        meta_details.update(
            {
                "dataset": dataset,
                "data_path": str(data_path),
                "split_plan": asdict(plan),
                "base_prediction_alignment": alignment,
            }
        )

        meta_probabilities = test_with_meta["meta_score"].to_numpy(dtype=np.float32)
        test_labels = test_with_meta["label"].to_numpy(dtype=np.int8)
        validation_selection_mask = (
            validation_frame["date"].astype(str) > meta_details["meta_fit_end"]
        )
        validation_selection_probabilities = meta_model.predict_proba(
            validation_frame.loc[
                validation_selection_mask,
                [f"{name}_score" for name in BASE_MODELS],
            ].to_numpy(dtype=np.float64)
        )[:, 1].astype(np.float32)
        validation_selection_labels = validation_frame.loc[
            validation_selection_mask,
            "label",
        ].to_numpy(dtype=np.int8)

        validation_thresholds = common.threshold_metrics(
            validation_selection_labels,
            validation_selection_probabilities,
            thresholds,
        )
        test_thresholds = common.threshold_metrics(
            test_labels,
            meta_probabilities,
            thresholds,
        )
        test_calibration = common.calibration_metrics(
            test_labels,
            meta_probabilities,
        )

        validation_frame.to_parquet(
            artifact_dir / "base_validation_predictions.parquet",
            index=False,
            compression="zstd",
        )
        test_with_meta.to_parquet(
            artifact_dir / "test_predictions.parquet",
            index=False,
            compression="zstd",
        )
        coefficients.to_csv(artifact_dir / "coefficients.csv", index=False)
        comparison.to_csv(artifact_dir / "test_model_comparison.csv", index=False)
        validation_thresholds.to_csv(
            artifact_dir / "validation_threshold_metrics.csv",
            index=False,
        )
        test_thresholds.to_csv(
            artifact_dir / "test_threshold_metrics.csv",
            index=False,
        )
        test_calibration.to_csv(artifact_dir / "test_calibration.csv", index=False)
        validation_frame[
            [f"{name}_score" for name in BASE_MODELS]
        ].corr().to_csv(artifact_dir / "validation_score_correlations.csv")
        joblib.dump(meta_model, artifact_dir / "meta_model.joblib")
        common.save_json(artifact_dir / "metrics.json", meta_details)

        best_base_pr_auc = float(
            comparison.loc[comparison["model"] != "linear_meta", "pr_auc"].max()
        )
        meta_pr_auc = float(
            comparison.loc[comparison["model"] == "linear_meta", "pr_auc"].iloc[0]
        )
        summaries.append(
            {
                "dataset": dataset,
                "meta_test_pr_auc": meta_pr_auc,
                "meta_test_roc_auc": float(meta_details["test_metrics"]["roc_auc"]),
                "best_base_test_pr_auc": best_base_pr_auc,
                "pr_auc_delta_vs_best_base": meta_pr_auc - best_base_pr_auc,
                "validation_selected_threshold": meta_details[
                    "validation_selected_threshold"
                ],
                "meta_fit_rows": meta_details["meta_fit_rows"],
                "meta_selection_rows": meta_details["meta_selection_rows"],
            }
        )

        print()
        print("Test comparison")
        print(
            comparison[
                ["model", "pr_auc", "roc_auc", "precision", "recall", "f1", "mcc"]
            ].to_string(index=False)
        )
        print()
        print("Meta coefficients")
        print(coefficients.to_string(index=False))
        print(
            f"Meta PR-AUC delta versus best base: "
            f"{meta_pr_auc - best_base_pr_auc:+.6f}"
        )

        del torch_models, booster, validation_frame, test_frame, test_with_meta
        if device.type == "cuda":
            torch.cuda.empty_cache()

    summary = pd.DataFrame(summaries)
    summary.to_csv(args.output_root / "summary.csv", index=False)
    print()
    print("=" * 110)
    print("FINAL LINEAR META SUMMARY")
    print(summary.to_string(index=False))
    print(f"Total time: {common.format_duration(time.perf_counter() - overall_start)}")
    print(f"Summary saved to: {(args.output_root / 'summary.csv').resolve()}")


if __name__ == "__main__":
    main()
