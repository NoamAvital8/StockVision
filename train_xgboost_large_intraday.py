from __future__ import annotations

import argparse
import gc
import math
import os
import tempfile
import time
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import xgboost as xgb
from tqdm import tqdm

import train_mlp_large_intraday as common


class ParquetDataIter(xgb.DataIter):
    def __init__(
        self,
        data_path: Path,
        split: str,
        plan: common.SplitPlan,
        state: common.PreprocessingState,
        split_rows: int,
        iterator_batch_rows: int,
        scan_batch_rows: int,
        cache_prefix: Path,
    ) -> None:
        super().__init__(
            cache_prefix=str(cache_prefix),
            release_data=True,
            on_host=False,
        )
        self.data_path = data_path
        self.split = split
        self.plan = plan
        self.state = state
        self.split_rows = split_rows
        self.iterator_batch_rows = iterator_batch_rows
        self.scan_batch_rows = scan_batch_rows
        self.pass_number = 0
        self.iterator = None
        self.progress: tqdm | None = None

    def reset(self) -> None:
        self.close_progress()
        self.pass_number += 1
        self.iterator = common.iter_model_batches(
            data_path=self.data_path,
            split=self.split,
            plan=self.plan,
            state=self.state,
            batch_size=self.iterator_batch_rows,
            scan_batch_rows=self.scan_batch_rows,
            shuffle=False,
            seed=0,
        )
        self.progress = tqdm(
            total=self.split_rows,
            desc=f"XGB matrix {self.split} pass {self.pass_number}",
            unit="rows",
            unit_scale=True,
            smoothing=0,
        )

    def next(self, input_data) -> bool:
        if self.iterator is None:
            self.reset()

        try:
            features, labels, _, _ = next(self.iterator)
        except StopIteration:
            self.close_progress()
            return False

        input_data(
            data=features,
            label=labels,
            feature_names=self.state.feature_columns,
        )
        if self.progress is not None:
            self.progress.update(len(labels))
        return True

    def close_progress(self) -> None:
        if self.progress is not None:
            self.progress.close()
            self.progress = None


class BoostingProgress(xgb.callback.TrainingCallback):
    def __init__(self, total_rounds: int) -> None:
        self.total_rounds = total_rounds
        self.progress: tqdm | None = None
        self.started_at = 0.0

    def before_training(self, model):
        self.started_at = time.perf_counter()
        self.progress = tqdm(
            total=self.total_rounds,
            desc="XGBoost rounds",
            unit="round",
            smoothing=0,
        )
        return model

    def after_iteration(self, model, epoch: int, evals_log: dict) -> bool:
        if self.progress is None:
            return False

        self.progress.update(1)
        postfix = {}
        for dataset_name in ("train", "val"):
            metrics = evals_log.get(dataset_name, {})
            for metric_name in ("aucpr", "auc", "logloss"):
                values = metrics.get(metric_name)
                if values:
                    postfix[f"{dataset_name}_{metric_name}"] = f"{values[-1]:.5f}"
        self.progress.set_postfix(postfix)
        return False

    def after_training(self, model):
        if self.progress is not None:
            self.progress.close()
            self.progress = None
        return model


def weighted_binary_log_loss(
    targets: np.ndarray,
    probabilities: np.ndarray,
    positive_weight: float,
) -> float:
    probabilities = np.clip(probabilities.astype(np.float64), 1e-7, 1 - 1e-7)
    targets = targets.astype(np.float64)
    losses = -(
        positive_weight * targets * np.log(probabilities)
        + (1 - targets) * np.log(1 - probabilities)
    )
    return float(losses.mean())


def flatten_evaluation_history(evals_result: dict) -> pd.DataFrame:
    rounds = max(
        (
            len(values)
            for metrics in evals_result.values()
            for values in metrics.values()
        ),
        default=0,
    )
    rows = []
    for round_index in range(rounds):
        row = {"round": round_index + 1}
        for dataset_name, metrics in evals_result.items():
            for metric_name, values in metrics.items():
                if round_index < len(values):
                    row[f"{dataset_name}_{metric_name}"] = values[round_index]
        rows.append(row)
    return pd.DataFrame(rows)


def write_test_predictions(
    data_path: Path,
    plan: common.SplitPlan,
    probabilities: np.ndarray,
    expected_targets: np.ndarray,
    per_symbol_threshold: float,
    predictions_path: Path | None,
    scan_batch_rows: int,
) -> dict[str, dict[str, int]]:
    parquet_file = pq.ParquetFile(data_path)
    accumulator: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "rows": 0,
            "actual_positive": 0,
            "predicted_positive": 0,
            "true_positive": 0,
            "false_positive": 0,
        }
    )
    writer: pq.ParquetWriter | None = None
    offset = 0

    progress = tqdm(
        total=len(probabilities),
        desc="write/align test predictions",
        unit="rows",
        unit_scale=True,
        smoothing=0,
    )
    try:
        for batch in parquet_file.iter_batches(
            batch_size=scan_batch_rows,
            columns=["symbol", "date", "label"],
            use_threads=True,
        ):
            mask = common.split_mask(
                batch.column(batch.schema.get_field_index("date")),
                "test",
                plan,
            )
            if not mask.any():
                continue

            filtered = batch.filter(pa.array(mask))
            rows = len(filtered)
            stop = offset + rows
            if stop > len(probabilities):
                raise ValueError("test metadata contains more rows than XGBoost predictions")

            symbols = np.asarray(
                filtered.column(filtered.schema.get_field_index("symbol")).to_numpy(
                    zero_copy_only=False
                ),
                dtype=object,
            )
            dates = np.asarray(
                filtered.column(filtered.schema.get_field_index("date")).to_numpy(
                    zero_copy_only=False
                ),
                dtype=object,
            )
            labels = np.asarray(
                filtered.column(filtered.schema.get_field_index("label")).to_numpy(
                    zero_copy_only=False
                ),
                dtype=np.int8,
            )
            expected = expected_targets[offset:stop].astype(np.int8, copy=False)
            if not np.array_equal(labels, expected):
                raise ValueError("test prediction order does not match parquet row order")

            batch_probabilities = probabilities[offset:stop].astype(np.float32, copy=False)
            common.per_symbol_rows(
                accumulator,
                symbols,
                labels,
                batch_probabilities,
                per_symbol_threshold,
            )

            if predictions_path is not None:
                prediction_table = pa.table(
                    {
                        "symbol": pa.array(symbols),
                        "date": pa.array(dates),
                        "label": pa.array(labels),
                        "probability": pa.array(batch_probabilities),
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

            offset = stop
            progress.update(rows)
    finally:
        if writer is not None:
            writer.close()
        parquet_file.close()
        progress.close()

    if offset != len(probabilities):
        raise ValueError(
            f"test metadata rows ({offset:,}) do not match predictions "
            f"({len(probabilities):,})"
        )
    return accumulator


def feature_importance_report(
    booster: xgb.Booster,
    feature_columns: list[str],
) -> pd.DataFrame:
    importance_maps = {
        importance_type: booster.get_score(importance_type=importance_type)
        for importance_type in ("gain", "weight", "cover")
    }
    rows = []
    for feature in feature_columns:
        rows.append(
            {
                "feature": feature,
                "gain": float(importance_maps["gain"].get(feature, 0)),
                "weight": float(importance_maps["weight"].get(feature, 0)),
                "cover": float(importance_maps["cover"].get(feature, 0)),
            }
        )
    report = pd.DataFrame(rows)
    total_gain = report["gain"].sum()
    report["gain_pct"] = (
        report["gain"] / total_gain * 100 if total_gain > 0 else 0
    )
    return report.sort_values(["gain", "weight"], ascending=False).reset_index(drop=True)


def train_dataset(
    data_path: Path,
    output_root: Path,
    cache_root: Path,
    plan: common.SplitPlan,
    state: common.PreprocessingState,
    stats: common.DatasetStats,
    params: dict,
    rounds: int,
    patience: int,
    max_bin: int,
    iterator_batch_rows: int,
    scan_batch_rows: int,
    positive_weight_multiplier: float,
    pos_weight_mode: str,
    thresholds: list[float],
    per_symbol_threshold: float,
    save_predictions: bool,
) -> dict:
    artifact_dir = output_root / data_path.stem
    artifact_dir.mkdir(parents=True, exist_ok=True)
    positive_weight = common.choose_pos_weight(
        stats,
        mode=pos_weight_mode,
        multiplier=positive_weight_multiplier,
    )
    train_params = dict(params)
    train_params["scale_pos_weight"] = positive_weight
    train_params["max_bin"] = max_bin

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
        f"XGBoost: hist, depth={train_params['max_depth']}, "
        f"eta={train_params['eta']}, max_bin={max_bin}, "
        f"scale_pos_weight={positive_weight:.4f}"
    )
    print(
        f"Best iteration metric: validation aucpr | max rounds={rounds} | "
        f"early-stop patience={patience}"
    )

    cache_root.mkdir(parents=True, exist_ok=True)
    training_start = time.perf_counter()
    with tempfile.TemporaryDirectory(
        prefix=f"xgb_{data_path.stem}_",
        dir=cache_root,
    ) as temporary_directory:
        cache_dir = Path(temporary_directory)
        train_iter = ParquetDataIter(
            data_path=data_path,
            split="train",
            plan=plan,
            state=state,
            split_rows=stats.split_rows["train"],
            iterator_batch_rows=iterator_batch_rows,
            scan_batch_rows=scan_batch_rows,
            cache_prefix=cache_dir / "train",
        )
        dtrain = xgb.ExtMemQuantileDMatrix(
            train_iter,
            nthread=train_params["nthread"],
            max_bin=max_bin,
        )
        train_iter.close_progress()

        val_iter = ParquetDataIter(
            data_path=data_path,
            split="val",
            plan=plan,
            state=state,
            split_rows=stats.split_rows["val"],
            iterator_batch_rows=iterator_batch_rows,
            scan_batch_rows=scan_batch_rows,
            cache_prefix=cache_dir / "val",
        )
        dval = xgb.ExtMemQuantileDMatrix(
            val_iter,
            nthread=train_params["nthread"],
            max_bin=max_bin,
            ref=dtrain,
        )
        val_iter.close_progress()

        evals_result: dict = {}
        booster = xgb.train(
            params=train_params,
            dtrain=dtrain,
            num_boost_round=rounds,
            evals=[(dtrain, "train"), (dval, "val")],
            early_stopping_rounds=patience,
            evals_result=evals_result,
            verbose_eval=False,
            callbacks=[BoostingProgress(rounds)],
        )
        best_iteration = int(booster.best_iteration)
        best_native_score = float(booster.best_score)
        best_booster = booster[: best_iteration + 1]

        val_probabilities = best_booster.predict(dval).astype(np.float32)
        val_targets = dval.get_label().astype(np.int8)
        val_loss = weighted_binary_log_loss(
            val_targets,
            val_probabilities,
            positive_weight,
        )
        val_metrics = common.classification_metrics(
            val_targets,
            val_probabilities,
            val_loss,
        )

        test_iter = ParquetDataIter(
            data_path=data_path,
            split="test",
            plan=plan,
            state=state,
            split_rows=stats.split_rows["test"],
            iterator_batch_rows=iterator_batch_rows,
            scan_batch_rows=scan_batch_rows,
            cache_prefix=cache_dir / "test",
        )
        dtest = xgb.ExtMemQuantileDMatrix(
            test_iter,
            nthread=train_params["nthread"],
            max_bin=max_bin,
            ref=dtrain,
        )
        test_iter.close_progress()
        test_probabilities = best_booster.predict(dtest).astype(np.float32)
        test_targets = dtest.get_label().astype(np.int8)
        test_loss = weighted_binary_log_loss(
            test_targets,
            test_probabilities,
            positive_weight,
        )
        test_metrics = common.classification_metrics(
            test_targets,
            test_probabilities,
            test_loss,
        )

        predictions_path = (
            artifact_dir / "test_predictions.parquet" if save_predictions else None
        )
        per_symbol_accumulator = write_test_predictions(
            data_path=data_path,
            plan=plan,
            probabilities=test_probabilities,
            expected_targets=test_targets,
            per_symbol_threshold=per_symbol_threshold,
            predictions_path=predictions_path,
            scan_batch_rows=scan_batch_rows,
        )

        validation_thresholds = common.threshold_metrics(
            val_targets,
            val_probabilities,
            thresholds,
        )
        test_thresholds = common.threshold_metrics(
            test_targets,
            test_probabilities,
            thresholds,
        )
        calibration = common.calibration_metrics(test_targets, test_probabilities)
        per_symbol = common.build_per_symbol_report(
            per_symbol_accumulator,
            threshold=per_symbol_threshold,
        )
        importance = feature_importance_report(best_booster, state.feature_columns)

        selected_val_row = validation_thresholds.sort_values(
            ["f1", "precision", "threshold"],
            ascending=[False, False, False],
        ).iloc[0]
        selected_threshold = float(selected_val_row["threshold"])
        selected_test_row = test_thresholds[
            test_thresholds["threshold"] == selected_threshold
        ].iloc[0]

        training_seconds = time.perf_counter() - training_start
        metrics = {
            "status": "trained",
            "architecture": "xgboost_hist_external_memory",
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
            "params": train_params,
            "best_iteration_zero_based": best_iteration,
            "best_round_one_based": best_iteration + 1,
            "rounds_completed": len(evals_result["val"]["aucpr"]),
            "early_stopped": len(evals_result["val"]["aucpr"]) < rounds,
            "selection_metric": "val_aucpr_native",
            "best_native_val_aucpr": best_native_score,
            "pos_weight_mode": pos_weight_mode,
            "positive_weight_multiplier": positive_weight_multiplier,
            "scale_pos_weight_used": positive_weight,
            "best_validation": val_metrics,
            "test": test_metrics,
            "validation_selected_threshold": selected_threshold,
            "test_at_validation_selected_threshold": selected_test_row.to_dict(),
            "per_symbol_report_threshold": per_symbol_threshold,
            "probability_summary": common.probability_summary(
                test_targets,
                test_probabilities,
            ),
            "training_seconds": training_seconds,
            "predictions_path": str(predictions_path) if predictions_path else None,
            "weighted_scores_are_calibrated_probabilities": False,
        }

        best_booster.save_model(artifact_dir / "model.ubj")
        common.save_json(artifact_dir / "metrics.json", metrics)
        common.save_json(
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
        flatten_evaluation_history(evals_result).to_csv(
            artifact_dir / "history.csv",
            index=False,
        )
        validation_thresholds.to_csv(
            artifact_dir / "validation_threshold_metrics.csv",
            index=False,
        )
        test_thresholds.to_csv(
            artifact_dir / "test_threshold_metrics.csv",
            index=False,
        )
        calibration.to_csv(artifact_dir / "test_calibration.csv", index=False)
        per_symbol.to_csv(artifact_dir / "test_per_symbol_metrics.csv", index=False)
        importance.to_csv(artifact_dir / "feature_importance.csv", index=False)

        print()
        print("-" * 110)
        print(
            f"BEST round={best_iteration + 1} | native validation aucpr="
            f"{best_native_score:.5f} | sklearn validation PR-AUC={val_metrics['pr_auc']:.5f}"
        )
        print(
            f"TEST rows={stats.split_rows['test']:,} | "
            f"positives={stats.positive_pct('test'):.3f}% | "
            f"PR-AUC={test_metrics['pr_auc']:.5f} | "
            f"ROC-AUC={test_metrics['roc_auc']:.5f} | "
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
            f"signals={int(selected_test_row['predicted_positive']):,}"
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
            test_thresholds[display_columns].to_string(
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
        print()
        print("Top 15 features by gain")
        print(
            importance[["feature", "gain", "gain_pct", "weight"]]
            .head(15)
            .to_string(index=False)
        )
        print(
            f"Finished {data_path.stem} in "
            f"{common.format_duration(training_seconds)}. Artifacts: {artifact_dir}"
        )

        del dtest, dval, dtrain, test_iter, val_iter, train_iter, booster, best_booster
        gc.collect()

    return metrics


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Train validation-selected external-memory XGBoost models on both "
            "large intraday labeled parquets."
        )
    )
    parser.add_argument(
        "--data-paths",
        nargs="+",
        type=Path,
        default=common.DEFAULT_DATA_PATHS,
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("model_artifacts/intraday_220stocks_xgboost"),
    )
    parser.add_argument(
        "--cache-root",
        type=Path,
        default=Path(tempfile.gettempdir()) / "stocks_xgboost_cache",
    )
    parser.add_argument("--rounds", type=int, default=1000)
    parser.add_argument("--patience", type=int, default=50)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--max-depth", type=int, default=8)
    parser.add_argument("--min-child-weight", type=float, default=10.0)
    parser.add_argument("--subsample", type=float, default=0.8)
    parser.add_argument("--colsample-bytree", type=float, default=0.8)
    parser.add_argument("--reg-alpha", type=float, default=0.0)
    parser.add_argument("--reg-lambda", type=float, default=1.0)
    parser.add_argument("--gamma", type=float, default=0.0)
    parser.add_argument("--max-bin", type=int, default=256)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--iterator-batch-rows", type=int, default=131072)
    parser.add_argument("--scan-batch-rows", type=int, default=131072)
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
    parser.add_argument("--clip-z", type=float, default=0.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-save-predictions", action="store_true")
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if args.rounds <= 0 or args.patience <= 0:
        raise ValueError("rounds and patience must be greater than 0")
    if args.patience > args.rounds:
        raise ValueError("patience cannot exceed rounds")
    if args.learning_rate <= 0:
        raise ValueError("learning_rate must be greater than 0")
    if args.max_depth <= 0 or args.max_bin < 2:
        raise ValueError("max_depth must be positive and max_bin must be at least 2")
    if not 0 < args.subsample <= 1 or not 0 < args.colsample_bytree <= 1:
        raise ValueError("subsample and colsample_bytree must be in (0, 1]")
    if args.threads <= 0:
        raise ValueError("threads must be greater than 0")
    if args.iterator_batch_rows <= 0 or args.scan_batch_rows < args.iterator_batch_rows:
        raise ValueError("scan_batch_rows must be at least iterator_batch_rows")
    if args.positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")


def main() -> None:
    args = parse_args()
    validate_args(args)
    data_paths = [Path(path) for path in args.data_paths]
    thresholds = common.make_thresholds(
        args.threshold_start,
        args.threshold_stop,
        args.threshold_step,
    )
    args.output_root.mkdir(parents=True, exist_ok=True)
    args.cache_root.mkdir(parents=True, exist_ok=True)

    print("Large intraday XGBoost training")
    print("-" * 110)
    print(f"XGBoost version: {xgb.__version__}")
    print(f"Datasets: {len(data_paths)}")
    print(f"Threads: {args.threads} of {os.cpu_count()} logical CPUs")
    print(f"Output: {args.output_root.resolve()}")
    print(f"Temporary external-memory cache: {args.cache_root.resolve()}")
    print("Inspecting parquet metadata")
    feature_columns, total_rows = common.validate_datasets(data_paths)
    print(f"Total model rows across both runs: {total_rows * len(data_paths):,}")

    plan, symbols = common.discover_global_split(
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
        stats = common.scan_dataset_stats(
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
    print("Validating all train features and fitting shared train-only scaling.")
    state = common.fit_preprocessing(
        data_path=data_paths[0],
        feature_columns=feature_columns,
        plan=plan,
        scan_batch_rows=args.scan_batch_rows,
        clip_z=args.clip_z,
    )
    print(
        f"Preprocessing ready: {len(feature_columns)} features, "
        f"{state.nonfinite_values:,} non-finite training feature values."
    )
    print("Strict finite-value checks: enabled for every matrix batch.")
    print("Imputation: disabled.")

    params = {
        "objective": "binary:logistic",
        "tree_method": "hist",
        "device": "cpu",
        "eta": args.learning_rate,
        "max_depth": args.max_depth,
        "min_child_weight": args.min_child_weight,
        "subsample": args.subsample,
        "colsample_bytree": args.colsample_bytree,
        "reg_alpha": args.reg_alpha,
        "reg_lambda": args.reg_lambda,
        "gamma": args.gamma,
        "eval_metric": ["logloss", "auc", "aucpr"],
        "nthread": args.threads,
        "seed": args.seed,
    }

    run_start = time.perf_counter()
    results = []
    for model_index, data_path in enumerate(data_paths, start=1):
        print()
        print(f"MODEL {model_index}/{len(data_paths)}")
        model_params = dict(params)
        model_params["seed"] = args.seed + model_index - 1
        result = train_dataset(
            data_path=data_path,
            output_root=args.output_root,
            cache_root=args.cache_root,
            plan=plan,
            state=state,
            stats=all_stats[data_path],
            params=model_params,
            rounds=args.rounds,
            patience=args.patience,
            max_bin=args.max_bin,
            iterator_batch_rows=args.iterator_batch_rows,
            scan_batch_rows=args.scan_batch_rows,
            positive_weight_multiplier=args.positive_weight_multiplier,
            pos_weight_mode=args.pos_weight_mode,
            thresholds=thresholds,
            per_symbol_threshold=args.per_symbol_threshold,
            save_predictions=not args.no_save_predictions,
        )
        results.append(result)

        elapsed = time.perf_counter() - run_start
        mean_model_seconds = elapsed / model_index
        remaining = mean_model_seconds * (len(data_paths) - model_index)
        print(
            f"Overall: {model_index}/{len(data_paths)} models complete | "
            f"elapsed={common.format_duration(elapsed)} | "
            f"estimated remaining={common.format_duration(remaining)}"
        )

    summary = pd.DataFrame(
        [
            {
                "dataset": result["dataset"],
                "rows": result["rows"],
                "symbols": result["symbols"],
                "features": result["features"],
                "best_round": result["best_round_one_based"],
                "rounds_completed": result["rounds_completed"],
                "scale_pos_weight": result["scale_pos_weight_used"],
                "val_pr_auc": result["best_validation"]["pr_auc"],
                "val_roc_auc": result["best_validation"]["roc_auc"],
                "test_pr_auc": result["test"]["pr_auc"],
                "test_roc_auc": result["test"]["roc_auc"],
                "test_precision_at_0p5": result["test"]["precision"],
                "test_recall_at_0p5": result["test"]["recall"],
                "test_f1_at_0p5": result["test"]["f1"],
                "training_seconds": result["training_seconds"],
            }
            for result in results
        ]
    )
    summary.to_csv(args.output_root / "summary.csv", index=False)

    print()
    print("=" * 110)
    print("FINAL XGBOOST SUMMARY")
    print(summary.to_string(index=False))
    print(f"Total training time: {common.format_duration(time.perf_counter() - run_start)}")
    print(f"Summary saved to: {(args.output_root / 'summary.csv').resolve()}")
    print(
        "Note: balanced positive weighting makes outputs ranking scores, "
        "not calibrated real-world probabilities."
    )


if __name__ == "__main__":
    main()
