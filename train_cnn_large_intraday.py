from __future__ import annotations

import argparse
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

import train_mlp_large_intraday as common


TEMPORAL_CHANNELS = ["open", "high", "low", "close", "volume"]
DEFAULT_BARS = 20


def group_count(channels: int) -> int:
    for groups in (8, 4, 2):
        if channels % groups == 0:
            return groups
    return 1


def build_temporal_layout(
    feature_columns: list[str],
    bars: int,
) -> tuple[list[int], list[int], list[str], list[str]]:
    feature_index = {name: index for index, name in enumerate(feature_columns)}
    temporal_names = []

    for channel in TEMPORAL_CHANNELS:
        for bars_ago in reversed(range(bars)):
            temporal_names.append(f"{channel}_{bars_ago}_bars_ago_pct")

    missing = [name for name in temporal_names if name not in feature_index]
    if missing:
        raise ValueError(
            "CNN temporal inputs are missing from the parquet: "
            f"{missing[:10]}{'...' if len(missing) > 10 else ''}"
        )

    temporal_indices = [feature_index[name] for name in temporal_names]
    temporal_index_set = set(temporal_indices)
    static_indices = [
        index for index in range(len(feature_columns)) if index not in temporal_index_set
    ]
    static_names = [feature_columns[index] for index in static_indices]
    if not static_indices:
        raise ValueError("CNN requires at least one non-temporal/static feature")

    return temporal_indices, static_indices, temporal_names, static_names


class TemporalCNNClassifier(nn.Module):
    def __init__(
        self,
        input_size: int,
        temporal_indices: list[int],
        static_indices: list[int],
        bars: int,
        temporal_channels: int,
        conv_channels: list[int],
        kernel_size: int,
        pool_output_size: int,
        static_hidden_size: int,
        head_hidden_sizes: list[int],
        dropout: float,
    ) -> None:
        super().__init__()
        if not conv_channels:
            raise ValueError("conv_channels cannot be empty")
        if kernel_size <= 0 or kernel_size % 2 == 0:
            raise ValueError("kernel_size must be a positive odd number")
        if pool_output_size <= 0 or pool_output_size > bars:
            raise ValueError("pool_output_size must be between 1 and bars")
        if len(temporal_indices) != bars * temporal_channels:
            raise ValueError("temporal index count does not match bars * channels")
        if len(temporal_indices) + len(static_indices) != input_size:
            raise ValueError("temporal/static feature partition does not cover all inputs")

        self.bars = bars
        self.temporal_channels = temporal_channels
        self.register_buffer(
            "temporal_indices",
            torch.tensor(temporal_indices, dtype=torch.long),
        )
        self.register_buffer(
            "static_indices",
            torch.tensor(static_indices, dtype=torch.long),
        )

        conv_layers: list[nn.Module] = []
        previous_channels = temporal_channels
        for output_channels in conv_channels:
            conv_layers.extend(
                [
                    nn.Conv1d(
                        previous_channels,
                        output_channels,
                        kernel_size=kernel_size,
                        padding=kernel_size // 2,
                    ),
                    nn.GroupNorm(group_count(output_channels), output_channels),
                    nn.ReLU(),
                    nn.Dropout(dropout * 0.5),
                ]
            )
            previous_channels = output_channels

        conv_layers.append(nn.AdaptiveAvgPool1d(pool_output_size))
        self.temporal_branch = nn.Sequential(*conv_layers)

        self.static_branch = nn.Sequential(
            nn.Linear(len(static_indices), static_hidden_size),
            nn.LayerNorm(static_hidden_size),
            nn.ReLU(),
            nn.Dropout(dropout),
        )

        previous_size = conv_channels[-1] * pool_output_size + static_hidden_size
        head_layers: list[nn.Module] = []
        for hidden_size in head_hidden_sizes:
            head_layers.extend(
                [
                    nn.Linear(previous_size, hidden_size),
                    nn.LayerNorm(hidden_size),
                    nn.ReLU(),
                    nn.Dropout(dropout),
                ]
            )
            previous_size = hidden_size
        head_layers.append(nn.Linear(previous_size, 1))
        self.head = nn.Sequential(*head_layers)

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        temporal = inputs.index_select(1, self.temporal_indices)
        temporal = temporal.reshape(
            len(inputs),
            self.temporal_channels,
            self.bars,
        )
        temporal_embedding = self.temporal_branch(temporal).flatten(start_dim=1)

        static = inputs.index_select(1, self.static_indices)
        static_embedding = self.static_branch(static)

        combined = torch.cat([temporal_embedding, static_embedding], dim=1)
        return self.head(combined).squeeze(-1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Train validation-selected temporal CNNs on the two large intraday "
            "parquets using the same pipeline and reports as the MLP trainer."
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
        default=Path("model_artifacts/intraday_220stocks_cnn"),
    )
    parser.add_argument("--bars", type=int, default=DEFAULT_BARS)
    parser.add_argument("--conv-channels", nargs="+", type=int, default=[32, 64, 64])
    parser.add_argument("--kernel-size", type=int, default=3)
    parser.add_argument("--pool-output-size", type=int, default=4)
    parser.add_argument("--static-hidden-size", type=int, default=128)
    parser.add_argument("--head-hidden-sizes", nargs="+", type=int, default=[256, 64])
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
    parser.add_argument("--torch-threads", type=int, default=0)
    parser.add_argument("--no-save-predictions", action="store_true")
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> None:
    if args.epochs <= 0 or args.patience <= 0:
        raise ValueError("epochs and patience must be greater than 0")
    if args.batch_size <= 1 or args.scan_batch_rows < args.batch_size:
        raise ValueError("scan_batch_rows must be at least batch_size")
    if args.bars <= 0:
        raise ValueError("bars must be greater than 0")
    if args.kernel_size <= 0 or args.kernel_size % 2 == 0:
        raise ValueError("kernel_size must be a positive odd number")
    if args.pool_output_size <= 0 or args.pool_output_size > args.bars:
        raise ValueError("pool_output_size must be between 1 and bars")
    if any(value <= 0 for value in args.conv_channels):
        raise ValueError("all conv_channels must be greater than 0")
    if args.static_hidden_size <= 0:
        raise ValueError("static_hidden_size must be greater than 0")
    if not args.head_hidden_sizes or any(value <= 0 for value in args.head_hidden_sizes):
        raise ValueError("head_hidden_sizes must contain positive values")
    if not 0 <= args.dropout < 1:
        raise ValueError("dropout must be in [0, 1)")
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

    print("Large intraday temporal CNN training")
    print("-" * 110)
    print(f"Datasets: {len(data_paths)}")
    print(f"Device: {device}")
    print(f"PyTorch CPU threads: {torch.get_num_threads()}")
    print(f"Logical CPUs visible: {os.cpu_count()}")
    print(f"Output: {args.output_root.resolve()}")
    print("Inspecting parquet metadata")
    feature_columns, total_rows = common.validate_datasets(data_paths)
    print(f"Total model rows across both runs: {total_rows * len(data_paths):,}")

    (
        temporal_indices,
        static_indices,
        temporal_names,
        static_names,
    ) = build_temporal_layout(feature_columns, bars=args.bars)
    print(
        f"CNN inputs: {len(TEMPORAL_CHANNELS)} channels x {args.bars} bars "
        f"({len(temporal_indices)} temporal features) + "
        f"{len(static_indices)} static features"
    )
    print(
        f"Temporal order: oldest -> newest | channels: {', '.join(TEMPORAL_CHANNELS)}"
    )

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
        "architecture": "temporal_cnn_1d",
        "input_size": len(feature_columns),
        "bars": args.bars,
        "temporal_channel_names": TEMPORAL_CHANNELS,
        "temporal_feature_names": temporal_names,
        "static_feature_names": static_names,
        "temporal_indices": temporal_indices,
        "static_indices": static_indices,
        "conv_channels": args.conv_channels,
        "kernel_size": args.kernel_size,
        "pool_output_size": args.pool_output_size,
        "static_hidden_size": args.static_hidden_size,
        "head_hidden_sizes": args.head_hidden_sizes,
        "dropout": args.dropout,
    }

    def model_factory(input_size: int) -> nn.Module:
        return TemporalCNNClassifier(
            input_size=input_size,
            temporal_indices=temporal_indices,
            static_indices=static_indices,
            bars=args.bars,
            temporal_channels=len(TEMPORAL_CHANNELS),
            conv_channels=args.conv_channels,
            kernel_size=args.kernel_size,
            pool_output_size=args.pool_output_size,
            static_hidden_size=args.static_hidden_size,
            head_hidden_sizes=args.head_hidden_sizes,
            dropout=args.dropout,
        )

    model_description = (
        f"Conv1D {len(TEMPORAL_CHANNELS)}x{args.bars} -> "
        f"{' -> '.join(map(str, args.conv_channels))}, "
        f"static {len(static_indices)} -> {args.static_hidden_size}, "
        f"head {' -> '.join(map(str, args.head_hidden_sizes))} -> 1"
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
    print("FINAL CNN SUMMARY")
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
