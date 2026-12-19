"""E1 baseline Logistic Regression training on UCI Shill Bidding with GroupKFold."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import numpy as np
from numpy.typing import NDArray
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from app.fraud.eda import EXPECTED_UCI_COLUMNS, compute_sha256
from app.fraud.features import (
    FEATURE_NAMES,
    RUNTIME_UCI_COMPATIBILITY,
    UCI_ID_COLUMNS,
    UCI_LABEL_COLUMN,
    extract_uci_row,
    to_ordered_vector,
)

E1_EXPERIMENT_ID = "E1"
E1_MODEL_NAME = "logistic_regression"
E1_MODEL_VERSION = "e1-lr-uci-v1"
DEFAULT_SEED = 42
DEFAULT_N_SPLITS = 5
DEFAULT_THRESHOLD = 0.5

METRICS_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment_id",
    "model",
    "model_version",
    "scope",
    "n_splits",
    "train_rows",
    "val_rows",
    "val_auctions",
    "val_positives",
    "positive_rate",
    "threshold",
    "pr_auc",
    "roc_auc",
    "precision",
    "recall",
    "f1",
    "tp",
    "fp",
    "tn",
    "fn",
    "tuned_threshold",
    "tuned_precision",
    "tuned_recall",
    "tuned_f1",
    "class_weight",
    "seed",
    "dataset_sha256",
    "git_commit",
)

PREDICTIONS_CSV_FIELDNAMES: tuple[str, ...] = (
    "record_id",
    "auction_id",
    "bidder_id",
    "fold",
    "y_true",
    "y_prob",
    "y_pred_05",
    "y_pred_tuned",
)


@dataclass(frozen=True)
class TrainConfig:
    """Configuration for reproducible E1 Logistic Regression training."""

    seed: int = DEFAULT_SEED
    n_splits: int = DEFAULT_N_SPLITS
    c_value: float = 1.0
    max_iter: int = 1000
    solver: str = "lbfgs"
    class_weight: str = "balanced"
    threshold: float = DEFAULT_THRESHOLD

    def __post_init__(self) -> None:
        if self.n_splits < 2:
            raise ValueError("n_splits must be at least 2")
        if not math.isfinite(self.c_value) or self.c_value <= 0.0:
            raise ValueError("c_value must be finite and greater than 0")
        if self.max_iter < 100:
            raise ValueError("max_iter must be at least 100")
        if not math.isfinite(self.threshold) or not 0.0 < self.threshold < 1.0:
            raise ValueError("threshold must be strictly between 0 and 1")


DEFAULT_TRAIN_CONFIG = TrainConfig()


@dataclass(frozen=True)
class UciDataset:
    """Loaded UCI dataset with 3 ID columns separated from the 9-feature matrix X."""

    record_ids: tuple[str, ...]
    auction_ids: tuple[str, ...]
    bidder_ids: tuple[str, ...]
    feature_names: tuple[str, ...]
    features: NDArray[np.float64]
    labels: NDArray[np.int64]
    dataset_sha256: str
    source_path: str


@dataclass(frozen=True)
class FoldSplit:
    """Single deterministic GroupKFold split indexed against dataset rows."""

    fold: int
    train_indices: tuple[int, ...]
    val_indices: tuple[int, ...]
    val_auction_ids: tuple[str, ...]


@dataclass(frozen=True)
class E1RunResult:
    """Metrics, OOF predictions, configuration metadata, and group splits for E1."""

    metrics_rows: list[dict[str, str]]
    prediction_rows: list[dict[str, str]]
    config_payload: dict[str, object]
    splits: tuple[FoldSplit, ...]


@dataclass(frozen=True)
class _BinaryMetrics:
    pr_auc: float
    roc_auc: float
    precision: float
    recall: float
    f1: float
    tp: int
    fp: int
    tn: int
    fn: int


def _detect_git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None


def _relative_display_path(path: Path) -> str:
    resolved = path.resolve()
    try:
        repo_root = Path(__file__).resolve().parents[3]
        return resolved.relative_to(repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def _fmt_float(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return ""
    return f"{value:.6f}"


def load_uci_dataset(csv_path: Path) -> UciDataset:
    """Load and validate UCI CSV, excluding Record_ID, Auction_ID, Bidder_ID, Class from X."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"UCI CSV file not found: {csv_path}")

    dataset_sha256 = compute_sha256(csv_path)
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError("UCI CSV file has no header row")
        columns = tuple(col.strip() for col in reader.fieldnames)
        missing_cols = [col for col in EXPECTED_UCI_COLUMNS if col not in columns]
        unexpected_cols = [col for col in columns if col not in EXPECTED_UCI_COLUMNS]
        if missing_cols or unexpected_cols:
            details: list[str] = []
            if missing_cols:
                details.append(f"missing columns: {', '.join(missing_cols)}")
            if unexpected_cols:
                details.append(f"unexpected columns: {', '.join(unexpected_cols)}")
            raise ValueError(f"Invalid UCI CSV schema ({'; '.join(details)})")
        rows = list(reader)

    if not rows:
        raise ValueError("UCI CSV file contains zero data rows")

    record_ids: list[str] = []
    auction_ids: list[str] = []
    bidder_ids: list[str] = []
    feature_vectors: list[list[float]] = []
    labels: list[int] = []

    for row_index, row in enumerate(rows, start=2):
        raw_record_id = (row.get("Record_ID") or "").strip()
        if not raw_record_id:
            raise ValueError(f"UCI row at line {row_index} is missing required Record_ID")
        raw_bidder_id = (row.get("Bidder_ID") or "").strip()
        if not raw_bidder_id:
            raise ValueError(f"UCI row at line {row_index} is missing required Bidder_ID")

        extracted, auction_group_id, label = extract_uci_row(row)
        ordered = to_ordered_vector(extracted.features)
        feature_vectors.append([np.nan if val is None else float(val) for val in ordered])
        record_ids.append(raw_record_id)
        auction_ids.append(auction_group_id)
        bidder_ids.append(raw_bidder_id)
        labels.append(label)

    feature_array = np.asarray(feature_vectors, dtype=np.float64)
    label_array = np.asarray(labels, dtype=np.int64)
    if feature_array.shape != (len(rows), len(FEATURE_NAMES)):
        raise ValueError("Unexpected feature matrix shape after UCI extraction")

    return UciDataset(
        record_ids=tuple(record_ids),
        auction_ids=tuple(auction_ids),
        bidder_ids=tuple(bidder_ids),
        feature_names=FEATURE_NAMES,
        features=feature_array,
        labels=label_array,
        dataset_sha256=dataset_sha256,
        source_path=_relative_display_path(csv_path),
    )


def build_group_splits(
    auction_ids: Sequence[str],
    labels: Sequence[int],
    *,
    n_splits: int = DEFAULT_N_SPLITS,
) -> tuple[FoldSplit, ...]:
    """Build deterministic GroupKFold splits by Auction_ID and verify zero group leakage."""
    if n_splits < 2:
        raise ValueError("n_splits must be at least 2")
    if len(auction_ids) != len(labels):
        raise ValueError("auction_ids and labels must have the same length")
    if not auction_ids:
        raise ValueError("Cannot build group splits from empty dataset")

    unique_auctions = set(auction_ids)
    if len(unique_auctions) < n_splits:
        raise ValueError(
            f"Need at least {n_splits} unique Auction_ID groups, found {len(unique_auctions)}"
        )

    splitter = GroupKFold(n_splits=n_splits)
    dummy_x = np.zeros((len(auction_ids), 1), dtype=np.float64)
    y_arr = np.asarray(labels, dtype=np.int64)
    groups_arr = np.asarray(auction_ids, dtype=object)

    splits: list[FoldSplit] = []
    seen_val_indices: list[int] = []

    for fold_idx, (train_idx, val_idx) in enumerate(
        splitter.split(dummy_x, y_arr, groups=groups_arr),
        start=1,
    ):
        train_tuple = tuple(int(i) for i in train_idx.tolist())
        val_tuple = tuple(int(i) for i in val_idx.tolist())

        train_groups = {auction_ids[i] for i in train_tuple}
        val_groups = {auction_ids[i] for i in val_tuple}
        overlap = train_groups & val_groups
        if overlap:
            raise ValueError(f"GroupKFold leakage detected in fold {fold_idx}: {sorted(overlap)}")

        train_classes = {int(labels[i]) for i in train_tuple}
        val_classes = {int(labels[i]) for i in val_tuple}
        if train_classes != {0, 1}:
            raise ValueError(
                f"Fold {fold_idx} training split is missing a binary class: {sorted(train_classes)}"
            )
        if val_classes != {0, 1}:
            raise ValueError(
                f"Fold {fold_idx} validation split is missing a binary class: {sorted(val_classes)}"
            )

        seen_val_indices.extend(val_tuple)
        splits.append(
            FoldSplit(
                fold=fold_idx,
                train_indices=train_tuple,
                val_indices=val_tuple,
                val_auction_ids=tuple(sorted(val_groups)),
            )
        )

    if sorted(seen_val_indices) != list(range(len(auction_ids))):
        raise ValueError("GroupKFold splits must cover every row exactly once in validation")

    return tuple(splits)


def compute_split_fingerprint(
    record_ids: Sequence[str],
    auction_ids: Sequence[str],
    splits: Sequence[FoldSplit],
) -> str:
    """Compute a deterministic SHA-256 fingerprint of fold assignments for F16 parity."""
    assignments = sorted(
        f"{split.fold}:{record_ids[idx]}:{auction_ids[idx]}"
        for split in splits
        for idx in split.val_indices
    )
    digest = hashlib.sha256()
    digest.update("\n".join(assignments).encode("utf-8"))
    return digest.hexdigest()


def build_lr_pipeline(config: TrainConfig) -> Pipeline:
    """Construct the fold-local Logistic Regression pipeline with balanced class weights."""
    return Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            (
                "model",
                LogisticRegression(
                    class_weight=config.class_weight,
                    C=config.c_value,
                    solver=config.solver,
                    max_iter=config.max_iter,
                    random_state=config.seed,
                ),
            ),
        ]
    )


def find_best_f1_threshold(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
) -> float:
    """Select the probability threshold on the PR curve maximizing F1 (ties pick smallest)."""
    precisions, recalls, thresholds = precision_recall_curve(y_true, y_prob)
    if thresholds.size == 0:
        return DEFAULT_THRESHOLD

    p_vals = precisions[:-1]
    r_vals = recalls[:-1]
    denom = p_vals + r_vals
    safe_denom = np.where(denom > 0.0, denom, 1.0)
    f1_scores = np.where(denom > 0.0, (2.0 * p_vals * r_vals) / safe_denom, 0.0)
    best_index = int(np.argmax(f1_scores))
    best_threshold = float(thresholds[best_index])
    return min(max(best_threshold, 1e-6), 1.0 - 1e-6)


def compute_binary_metrics(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    *,
    threshold: float,
) -> _BinaryMetrics:
    y_pred = (y_prob >= threshold).astype(np.int64)
    pr_auc = float(average_precision_score(y_true, y_prob))
    roc_auc = float(roc_auc_score(y_true, y_prob))
    precision = float(precision_score(y_true, y_pred, zero_division=0))
    recall = float(recall_score(y_true, y_pred, zero_division=0))
    f1 = float(f1_score(y_true, y_pred, zero_division=0))
    cm = confusion_matrix(y_true, y_pred, labels=[0, 1])
    tn, fp, fn, tp = (int(cm[0, 0]), int(cm[0, 1]), int(cm[1, 0]), int(cm[1, 1]))
    return _BinaryMetrics(
        pr_auc=pr_auc,
        roc_auc=roc_auc,
        precision=precision,
        recall=recall,
        f1=f1,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
    )


def _format_metrics_row(
    *,
    config: TrainConfig,
    scope: str,
    train_rows: int | None,
    val_rows: int | None,
    val_auctions: int | None,
    val_positives: int | None,
    positive_rate: float | None,
    default_metrics: _BinaryMetrics,
    tuned_threshold: float | None,
    tuned_metrics: _BinaryMetrics | None,
    dataset_sha256: str,
    git_commit: str | None,
    threshold_override: float | None = None,
) -> dict[str, str]:
    threshold_val = config.threshold if threshold_override is None else threshold_override
    return {
        "experiment_id": E1_EXPERIMENT_ID,
        "model": E1_MODEL_NAME,
        "model_version": E1_MODEL_VERSION,
        "scope": scope,
        "n_splits": str(config.n_splits),
        "train_rows": "" if train_rows is None else str(train_rows),
        "val_rows": "" if val_rows is None else str(val_rows),
        "val_auctions": "" if val_auctions is None else str(val_auctions),
        "val_positives": "" if val_positives is None else str(val_positives),
        "positive_rate": _fmt_float(positive_rate),
        "threshold": _fmt_float(threshold_val),
        "pr_auc": _fmt_float(default_metrics.pr_auc),
        "roc_auc": _fmt_float(default_metrics.roc_auc),
        "precision": _fmt_float(default_metrics.precision),
        "recall": _fmt_float(default_metrics.recall),
        "f1": _fmt_float(default_metrics.f1),
        "tp": "" if val_rows is None else str(default_metrics.tp),
        "fp": "" if val_rows is None else str(default_metrics.fp),
        "tn": "" if val_rows is None else str(default_metrics.tn),
        "fn": "" if val_rows is None else str(default_metrics.fn),
        "tuned_threshold": _fmt_float(tuned_threshold),
        "tuned_precision": _fmt_float(tuned_metrics.precision if tuned_metrics else None),
        "tuned_recall": _fmt_float(tuned_metrics.recall if tuned_metrics else None),
        "tuned_f1": _fmt_float(tuned_metrics.f1 if tuned_metrics else None),
        "class_weight": config.class_weight,
        "seed": str(config.seed),
        "dataset_sha256": dataset_sha256,
        "git_commit": git_commit or "",
    }


def _runtime_compatibility_metadata() -> dict[str, object]:
    incompatible: dict[str, dict[str, object]] = {}
    for name, spec in RUNTIME_UCI_COMPATIBILITY.items():
        if spec.parity_status != "compatible":
            incompatible[name] = {
                "uci_column": spec.uci_column,
                "uci_unit": spec.uci_unit,
                "runtime_unit": spec.runtime_unit,
                "parity_status": spec.parity_status,
                "notes": spec.notes,
            }
    return {
        "compatible_for_direct_runtime_inference": False,
        "reason": (
            "E1 baseline is trained on normalized UCI Shill Bidding features; "
            "runtime_v1 differs in unit/scale or availability on 5 of 9 features."
        ),
        "incompatible_features": incompatible,
    }


def evaluate_e1_baseline(
    dataset: UciDataset,
    config: TrainConfig = DEFAULT_TRAIN_CONFIG,
    *,
    git_commit: str | None = None,
) -> E1RunResult:
    """Run GroupKFold CV for E1 Logistic Regression without ID or preprocessing leakage."""
    resolved_commit = git_commit if git_commit is not None else _detect_git_commit()
    splits = build_group_splits(
        dataset.auction_ids,
        [int(v) for v in dataset.labels],
        n_splits=config.n_splits,
    )
    split_fingerprint = compute_split_fingerprint(
        dataset.record_ids,
        dataset.auction_ids,
        splits,
    )

    n_rows = len(dataset.labels)
    oof_probs = np.zeros(n_rows, dtype=np.float64)
    oof_folds = np.zeros(n_rows, dtype=np.int64)
    fold_coef_rows: list[list[float]] = []
    fold_intercepts: list[float] = []
    fold_default_metrics: list[_BinaryMetrics] = []
    fold_tuned_metrics: list[_BinaryMetrics] = []
    fold_tuned_thresholds: list[float] = []
    metrics_rows: list[dict[str, str]] = []

    for split in splits:
        train_idx = np.asarray(split.train_indices, dtype=np.int64)
        val_idx = np.asarray(split.val_indices, dtype=np.int64)

        pipeline = build_lr_pipeline(config)
        pipeline.fit(dataset.features[train_idx], dataset.labels[train_idx])

        val_probs = np.asarray(
            pipeline.predict_proba(dataset.features[val_idx])[:, 1],
            dtype=np.float64,
        )
        oof_probs[val_idx] = val_probs
        oof_folds[val_idx] = split.fold

        lr_model = cast(LogisticRegression, pipeline.named_steps["model"])
        fold_coef_rows.append([float(v) for v in lr_model.coef_[0].tolist()])
        fold_intercepts.append(float(lr_model.intercept_[0]))

        y_val = dataset.labels[val_idx]
        default_metrics = compute_binary_metrics(y_val, val_probs, threshold=config.threshold)
        tuned_threshold = find_best_f1_threshold(y_val, val_probs)
        tuned_metrics = compute_binary_metrics(y_val, val_probs, threshold=tuned_threshold)

        fold_default_metrics.append(default_metrics)
        fold_tuned_metrics.append(tuned_metrics)
        fold_tuned_thresholds.append(tuned_threshold)

        val_pos = int(np.sum(y_val == 1))
        metrics_rows.append(
            _format_metrics_row(
                config=config,
                scope=f"fold_{split.fold}",
                train_rows=len(split.train_indices),
                val_rows=len(split.val_indices),
                val_auctions=len(split.val_auction_ids),
                val_positives=val_pos,
                positive_rate=val_pos / len(split.val_indices),
                default_metrics=default_metrics,
                tuned_threshold=tuned_threshold,
                tuned_metrics=tuned_metrics,
                dataset_sha256=dataset.dataset_sha256,
                git_commit=resolved_commit,
            )
        )

    oof_default_metrics = compute_binary_metrics(
        dataset.labels,
        oof_probs,
        threshold=config.threshold,
    )
    oof_tuned_threshold = find_best_f1_threshold(dataset.labels, oof_probs)
    oof_tuned_metrics = compute_binary_metrics(
        dataset.labels,
        oof_probs,
        threshold=oof_tuned_threshold,
    )
    total_positives = int(np.sum(dataset.labels == 1))
    metrics_rows.append(
        _format_metrics_row(
            config=config,
            scope="oof_overall",
            train_rows=n_rows,
            val_rows=n_rows,
            val_auctions=len(set(dataset.auction_ids)),
            val_positives=total_positives,
            positive_rate=total_positives / n_rows,
            default_metrics=oof_default_metrics,
            tuned_threshold=oof_tuned_threshold,
            tuned_metrics=oof_tuned_metrics,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
        )
    )

    mean_default = _BinaryMetrics(
        pr_auc=statistics.fmean(m.pr_auc for m in fold_default_metrics),
        roc_auc=statistics.fmean(m.roc_auc for m in fold_default_metrics),
        precision=statistics.fmean(m.precision for m in fold_default_metrics),
        recall=statistics.fmean(m.recall for m in fold_default_metrics),
        f1=statistics.fmean(m.f1 for m in fold_default_metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    mean_tuned = _BinaryMetrics(
        pr_auc=mean_default.pr_auc,
        roc_auc=mean_default.roc_auc,
        precision=statistics.fmean(m.precision for m in fold_tuned_metrics),
        recall=statistics.fmean(m.recall for m in fold_tuned_metrics),
        f1=statistics.fmean(m.f1 for m in fold_tuned_metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    metrics_rows.append(
        _format_metrics_row(
            config=config,
            scope="fold_mean",
            train_rows=None,
            val_rows=None,
            val_auctions=None,
            val_positives=None,
            positive_rate=None,
            default_metrics=mean_default,
            tuned_threshold=statistics.fmean(fold_tuned_thresholds),
            tuned_metrics=mean_tuned,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
        )
    )

    std_default = _BinaryMetrics(
        pr_auc=statistics.stdev(m.pr_auc for m in fold_default_metrics),
        roc_auc=statistics.stdev(m.roc_auc for m in fold_default_metrics),
        precision=statistics.stdev(m.precision for m in fold_default_metrics),
        recall=statistics.stdev(m.recall for m in fold_default_metrics),
        f1=statistics.stdev(m.f1 for m in fold_default_metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    std_tuned = _BinaryMetrics(
        pr_auc=std_default.pr_auc,
        roc_auc=std_default.roc_auc,
        precision=statistics.stdev(m.precision for m in fold_tuned_metrics),
        recall=statistics.stdev(m.recall for m in fold_tuned_metrics),
        f1=statistics.stdev(m.f1 for m in fold_tuned_metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    metrics_rows.append(
        _format_metrics_row(
            config=config,
            scope="fold_std",
            train_rows=None,
            val_rows=None,
            val_auctions=None,
            val_positives=None,
            positive_rate=None,
            default_metrics=std_default,
            tuned_threshold=statistics.stdev(fold_tuned_thresholds),
            tuned_metrics=std_tuned,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
            threshold_override=0.0,
        )
    )

    prediction_rows: list[dict[str, str]] = []
    for idx in range(n_rows):
        prob = float(oof_probs[idx])
        prediction_rows.append(
            {
                "record_id": dataset.record_ids[idx],
                "auction_id": dataset.auction_ids[idx],
                "bidder_id": dataset.bidder_ids[idx],
                "fold": str(int(oof_folds[idx])),
                "y_true": str(int(dataset.labels[idx])),
                "y_prob": f"{prob:.8f}",
                "y_pred_05": "1" if prob >= config.threshold else "0",
                "y_pred_tuned": "1" if prob >= oof_tuned_threshold else "0",
            }
        )

    mean_coefs = {
        name: round(statistics.fmean(row[idx] for row in fold_coef_rows), 6)
        for idx, name in enumerate(dataset.feature_names)
    }

    config_payload: dict[str, object] = {
        "experiment_id": E1_EXPERIMENT_ID,
        "model": E1_MODEL_NAME,
        "model_version": E1_MODEL_VERSION,
        "seed": config.seed,
        "n_splits": config.n_splits,
        "group_key": "Auction_ID",
        "split_strategy": "GroupKFold",
        "split_fingerprint_sha256": split_fingerprint,
        "feature_names": list(dataset.feature_names),
        "excluded_columns": [*UCI_ID_COLUMNS, UCI_LABEL_COLUMN],
        "preprocessing": {
            "imputer": "SimpleImputer(strategy='median')",
            "scaler": "StandardScaler()",
            "fit_scope": "inside_each_training_fold",
        },
        "hyperparameters": {
            "class_weight": config.class_weight,
            "C": config.c_value,
            "solver": config.solver,
            "max_iter": config.max_iter,
            "random_state": config.seed,
            "default_threshold": config.threshold,
        },
        "dataset": {
            "source_path": dataset.source_path,
            "dataset_sha256": dataset.dataset_sha256,
            "row_count": n_rows,
            "unique_auctions": len(set(dataset.auction_ids)),
            "unique_bidders": len(set(dataset.bidder_ids)),
            "positive_count": total_positives,
            "negative_count": n_rows - total_positives,
            "positive_rate": round(total_positives / n_rows, 6),
        },
        "fold_summary": {
            "pr_auc_mean": round(mean_default.pr_auc, 6),
            "pr_auc_std": round(std_default.pr_auc, 6),
            "roc_auc_mean": round(mean_default.roc_auc, 6),
            "roc_auc_std": round(std_default.roc_auc, 6),
            "f1_at_05_mean": round(mean_default.f1, 6),
            "f1_at_05_std": round(std_default.f1, 6),
            "f1_tuned_mean": round(mean_tuned.f1, 6),
            "f1_tuned_std": round(std_tuned.f1, 6),
        },
        "oof_summary": {
            "pr_auc": round(oof_default_metrics.pr_auc, 6),
            "roc_auc": round(oof_default_metrics.roc_auc, 6),
            "default_threshold": config.threshold,
            "precision_at_05": round(oof_default_metrics.precision, 6),
            "recall_at_05": round(oof_default_metrics.recall, 6),
            "f1_at_05": round(oof_default_metrics.f1, 6),
            "tuned_threshold": round(oof_tuned_threshold, 6),
            "precision_tuned": round(oof_tuned_metrics.precision, 6),
            "recall_tuned": round(oof_tuned_metrics.recall, 6),
            "f1_tuned": round(oof_tuned_metrics.f1, 6),
            "threshold_selection_note": (
                "Tuned threshold is reference OOF max-F1 only; "
                "final operating threshold selection belongs to E4/T-F03."
            ),
        },
        "mean_standardized_coefficients": mean_coefs,
        "mean_intercept": round(statistics.fmean(fold_intercepts), 6),
        "runtime_compatibility": _runtime_compatibility_metadata(),
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "git_commit": resolved_commit,
    }

    return E1RunResult(
        metrics_rows=metrics_rows,
        prediction_rows=prediction_rows,
        config_payload=config_payload,
        splits=splits,
    )


def run_e1_baseline(
    csv_path: Path,
    metrics_output_path: Path,
    predictions_output_path: Path,
    config_output_path: Path,
    *,
    config: TrainConfig = DEFAULT_TRAIN_CONFIG,
    git_commit: str | None = None,
) -> E1RunResult:
    """Load UCI dataset, run E1 Logistic Regression CV, and persist metrics/predictions/config."""
    dataset = load_uci_dataset(csv_path)
    result = evaluate_e1_baseline(dataset, config=config, git_commit=git_commit)

    metrics_output_path.parent.mkdir(parents=True, exist_ok=True)
    with metrics_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=METRICS_CSV_FIELDNAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(result.metrics_rows)

    predictions_output_path.parent.mkdir(parents=True, exist_ok=True)
    with predictions_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=PREDICTIONS_CSV_FIELDNAMES,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(result.prediction_rows)

    config_output_path.parent.mkdir(parents=True, exist_ok=True)
    config_output_path.write_text(
        json.dumps(result.config_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Train E1 baseline Logistic Regression on UCI Shill Bidding using GroupKFold."
    )
    parser.add_argument("--input", type=Path, required=True, help="Path to UCI CSV dataset")
    parser.add_argument(
        "--output-metrics",
        type=Path,
        required=True,
        help="Path to write results/fraud_e1.csv",
    )
    parser.add_argument(
        "--output-predictions",
        type=Path,
        required=True,
        help="Path to write results/fraud_e1_predictions.csv",
    )
    parser.add_argument(
        "--output-config",
        type=Path,
        required=True,
        help="Path to write results/fraud_e1_config.json",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--n-splits", type=int, default=DEFAULT_N_SPLITS)
    parser.add_argument("--git-commit", type=str, default=None)
    args = parser.parse_args(argv)

    config = TrainConfig(seed=args.seed, n_splits=args.n_splits)
    result = run_e1_baseline(
        args.input,
        args.output_metrics,
        args.output_predictions,
        args.output_config,
        config=config,
        git_commit=args.git_commit,
    )
    oof_summary = cast(dict[str, object], result.config_payload["oof_summary"])
    print(
        f"E1 training complete: rows={len(result.prediction_rows)} "
        f"pr_auc={oof_summary['pr_auc']} roc_auc={oof_summary['roc_auc']} "
        f"f1_at_05={oof_summary['f1_at_05']} f1_tuned={oof_summary['f1_tuned']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
