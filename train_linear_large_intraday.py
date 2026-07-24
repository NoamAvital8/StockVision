from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import pandas as pd
import torch
from torch import nn

import train_mlp_large_intraday as common


class LinearLogisticClassifier(nn.Module):
    """A single linear logit over all standardized input features."""

    def __init__(self, input_size: int) -> None:
        super().__init__()
        self.linear = nn.Linear(input_size, 1)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return self.linear(inputs).squeeze(-1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Train validation-selected linear logistic baselines on the large "
            "intraday parquets using the shared streaming pipeline."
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
        default=Path("model_artifacts/intraday_220stocks_linear"),
    )
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--patience", type=int, default=5)
    parser.add_argument("--min-delta", type=float, default=1e-4)
    parser.add_argument("--batch-size", type=int, default=32768)
    parser.add_argument("--scan-batch-rows", type=int, default=131072)
    parser.add_argument("--learning-rate", type=float, default=1e-2)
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


def validate_args(args: argparse.Namespace) -> None:
    if args.epochs <= 0 or args.patience <= 0:
        raise ValueError("epochs and patience must be greater than 0")
    if args.batch_size <= 1 or args.scan_batch_rows < args.batch_size:
        raise ValueError("scan_batch_rows must be at least batch_size")
    if args.learning_rate <= 0 or args.weight_decay < 0:
        raise ValueError("learning_rate must be positive and weight_decay nonnegative")
    if args.positive_weight_multiplier <= 0:
        raise ValueError("positive_weight_multiplier must be greater than 0")
    if args.torch_threads < 0:
        raise ValueError("torch_threads cannot be negative")


def main() -> None:
    args = parse_args()
    validate_args(args)
    if args.torch_threads:
        torch.set_num_threads(args.torch_threads)

    data_paths = [Path(path) for path in args.data_paths]
    thresholds = common.make_thresholds(
        args.threshold_start,
        args.threshold_stop,
        args.threshold_step,
    )
    device = torch.device("cpu" if args.cpu or not torch.cuda.is_available() else "cuda")
    args.output_root.mkdir(parents=True, exist_ok=True)

    print("Large intraday linear logistic training")
    print("-" * 110)
    print(f"Datasets: {len(data_paths)}")
    print(f"Device: {device}")
    print(f"PyTorch CPU threads: {torch.get_num_threads()}")
    print(f"Logical CPUs visible: {os.cpu_count()}")
    print(f"Output: {args.output_root.resolve()}")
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
    print("Fitting shared train-only preprocessing for both label configurations.")
    state = common.fit_preprocessing(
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

    model_config = {
        "architecture": "linear_logistic",
        "input_size": len(feature_columns),
    }

    def model_factory(input_size: int) -> nn.Module:
        return LinearLogisticClassifier(input_size)

    model_description = (
        f"Linear logistic {len(feature_columns)} -> 1 "
        f"({len(feature_columns) + 1:,} parameters)"
    )

    run_start = time.perf_counter()
    results = []
    for model_index, data_path in enumerate(data_paths, start=1):
        print()
        print(f"MODEL {model_index}/{len(data_paths)}")
        result = common.train_dataset(
            data_path=data_path,
            output_root=args.output_root,
            plan=plan,
            state=state,
            stats=all_stats[data_path],
            hidden_sizes=[],
            dropout=0.0,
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
            model_factory=model_factory,
            model_config_override=model_config,
            model_description=model_description,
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
                "validation_selected_threshold": result[
                    "validation_selected_threshold"
                ],
                "training_seconds": result["training_seconds"],
            }
            for result in results
        ]
    )
    summary.to_csv(args.output_root / "summary.csv", index=False)

    print()
    print("=" * 110)
    print("FINAL LINEAR SUMMARY")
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
    print(f"Total training time: {common.format_duration(time.perf_counter() - run_start)}")
    print(f"Summary saved to: {(args.output_root / 'summary.csv').resolve()}")
    print(
        "Note: balanced positive weighting makes sigmoid outputs ranking scores, "
        "not calibrated real-world probabilities."
    )


if __name__ == "__main__":
    main()
