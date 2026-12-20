"""E1 baseline Logistic Regression training on UCI Shill Bidding with GroupKFold."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
import statistics
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

import joblib
import numpy as np
import sklearn
from lightgbm import LGBMClassifier
from numpy.typing import NDArray
from sklearn.ensemble import RandomForestClassifier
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
REFERENCE_PRECISION = 0.90

E2_EXPERIMENT_ID = "E2"
E2_MODEL_NAME = "random_forest"
E3_EXPERIMENT_ID = "E3"
E3_MODEL_NAME = "lightgbm"
TREE_EXPERIMENTS = {
    E2_EXPERIMENT_ID: E2_MODEL_NAME,
    E3_EXPERIMENT_ID: E3_MODEL_NAME,
}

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

TREE_METRICS_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment_id",
    "model",
    "model_version",
    "experiment",
    "modelVersion",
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
    "reference_precision",
    "recall_at_reference_precision",
    "train_seconds",
    "class_weight",
    "seed",
    "dataset_sha256",
    "git_commit",
    "commit_hash",
    "config_hash",
    "data_manifest_hash",
    "library_versions",
)

TREE_PREDICTIONS_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment",
    "model",
    "modelVersion",
    "record_id",
    "auction_id",
    "bidder_id",
    "fold",
    "y_true",
    "y_prob",
    "y_pred_05",
    "y_pred_tuned",
    "y_pred",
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


TreeExperiment = Literal["E2", "E3"]


@dataclass(frozen=True)
class TreeTrainConfig:
    """Configuration for reproducible RF or LightGBM training."""

    experiment: TreeExperiment
    seed: int = DEFAULT_SEED
    n_splits: int = DEFAULT_N_SPLITS
    class_weight: str = "balanced"
    threshold_selection: str = "oof_max_f1"
    reference_precision: float = REFERENCE_PRECISION
    n_estimators: int = 300
    max_depth: int | None = None
    min_samples_leaf: int = 1
    max_features: str | float | None = "sqrt"
    learning_rate: float = 0.05
    num_leaves: int = 31
    min_child_samples: int = 20
    subsample: float = 0.9
    colsample_bytree: float = 0.9
    reg_lambda: float = 0.0

    def __post_init__(self) -> None:
        if self.experiment not in TREE_EXPERIMENTS:
            raise ValueError(f"Unsupported tree experiment: {self.experiment}")
        if self.n_splits < 2:
            raise ValueError("n_splits must be at least 2")
        if self.n_estimators < 10:
            raise ValueError("n_estimators must be at least 10")
        if self.reference_precision <= 0.0 or self.reference_precision >= 1.0:
            raise ValueError("reference_precision must be strictly between 0 and 1")
        if self.threshold_selection != "oof_max_f1":
            raise ValueError("threshold_selection must be 'oof_max_f1'")
        if self.experiment == "E2":
            if self.min_samples_leaf < 1:
                raise ValueError("min_samples_leaf must be at least 1")
        else:
            if not 0.0 < self.learning_rate <= 1.0:
                raise ValueError("learning_rate must be in (0, 1]")
            if self.num_leaves < 2:
                raise ValueError("num_leaves must be at least 2")
            if self.min_child_samples < 1:
                raise ValueError("min_child_samples must be at least 1")
            if not 0.0 < self.subsample <= 1.0:
                raise ValueError("subsample must be in (0, 1]")
            if not 0.0 < self.colsample_bytree <= 1.0:
                raise ValueError("colsample_bytree must be in (0, 1]")


@dataclass(frozen=True)
class TreeRunResult:
    """Metrics, OOF predictions, configuration metadata, and group splits for E2/E3."""

    experiment: TreeExperiment
    model_name: str
    model_version: str
    config_hash: str
    metrics_rows: list[dict[str, str]]
    prediction_rows: list[dict[str, str]]
    config_payload: dict[str, object]
    splits: tuple[FoldSplit, ...]
    full_pipeline: Pipeline
    oof_probabilities: NDArray[np.float64]
    runtime_simulated_probabilities: NDArray[np.float64]
    selected_threshold: float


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


def build_splits_from_e1_predictions(
    dataset: UciDataset,
    predictions_path: Path,
    *,
    n_splits: int,
) -> tuple[FoldSplit, ...]:
    """Reconstruct E1's authoritative fold assignments from saved OOF predictions."""
    with predictions_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        required = {"record_id", "auction_id", "fold"}
        if reader.fieldnames is None or not required.issubset(reader.fieldnames):
            raise ValueError("E1 predictions file is missing record_id/auction_id/fold columns")
        rows = list(reader)

    if len(rows) != len(dataset.labels):
        raise ValueError(
            f"E1 predictions row count mismatch: expected {len(dataset.labels)}, found {len(rows)}"
        )

    val_indices_by_fold: list[list[int]] = [[] for _ in range(n_splits)]
    for idx, row in enumerate(rows):
        if (
            row["record_id"] != dataset.record_ids[idx]
            or row["auction_id"] != dataset.auction_ids[idx]
        ):
            raise ValueError(
                f"E1 predictions row order mismatch at row {idx + 2}: "
                f"expected {dataset.record_ids[idx]}/{dataset.auction_ids[idx]}, "
                f"found {row['record_id']}/{row['auction_id']}"
            )
        try:
            fold = int(row["fold"])
        except ValueError as exc:
            raise ValueError(f"Invalid E1 fold at row {idx + 2}: {row['fold']!r}") from exc
        if fold < 1 or fold > n_splits:
            raise ValueError(f"Invalid E1 fold at row {idx + 2}: {fold}")
        val_indices_by_fold[fold - 1].append(idx)

    splits: list[FoldSplit] = []
    seen_val_indices: list[int] = []
    for fold, val_indices in enumerate(val_indices_by_fold, start=1):
        if not val_indices:
            raise ValueError(f"E1 predictions contain no rows for fold {fold}")
        val_tuple = tuple(val_indices)
        train_tuple = tuple(i for i in range(len(rows)) if i not in set(val_tuple))
        train_groups = {dataset.auction_ids[i] for i in train_tuple}
        val_groups = {dataset.auction_ids[i] for i in val_tuple}
        if train_groups & val_groups:
            raise ValueError(f"E1 predictions contain group leakage in fold {fold}")
        seen_val_indices.extend(val_tuple)
        splits.append(
            FoldSplit(
                fold=fold,
                train_indices=train_tuple,
                val_indices=val_tuple,
                val_auction_ids=tuple(sorted(val_groups)),
            )
        )

    if sorted(seen_val_indices) != list(range(len(rows))):
        raise ValueError("E1 predictions do not cover every row exactly once")
    return tuple(splits)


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


def build_tree_pipeline(config: TreeTrainConfig) -> Pipeline:
    """Construct a fold-local tree pipeline with shared imputation/scaling."""
    steps: list[tuple[str, object]] = [
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
    ]
    if config.experiment == "E2":
        model = RandomForestClassifier(
            n_estimators=config.n_estimators,
            max_depth=config.max_depth,
            min_samples_leaf=config.min_samples_leaf,
            max_features=config.max_features,
            class_weight=config.class_weight,
            random_state=config.seed,
            n_jobs=1,
        )
    else:
        model = LGBMClassifier(
            objective="binary",
            n_estimators=config.n_estimators,
            learning_rate=config.learning_rate,
            num_leaves=config.num_leaves,
            max_depth=-1,
            min_child_samples=config.min_child_samples,
            subsample=config.subsample,
            colsample_bytree=config.colsample_bytree,
            reg_lambda=config.reg_lambda,
            class_weight=config.class_weight,
            random_state=config.seed,
            n_jobs=1,
            verbosity=-1,
            deterministic=True,
            force_col_wise=True,
        )
    steps.append(("model", model))
    return Pipeline(steps=steps)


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


def find_recall_at_precision(
    y_true: NDArray[np.int64],
    y_prob: NDArray[np.float64],
    *,
    reference_precision: float,
) -> float:
    """Return maximum recall at or above a reference precision."""
    precisions, recalls, thresholds = precision_recall_curve(y_true, y_prob)
    if thresholds.size == 0:
        return 0.0
    eligible = np.flatnonzero(precisions[:-1] >= reference_precision)
    if eligible.size == 0:
        return 0.0
    return float(np.max(recalls[eligible]))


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


def _tree_hyperparameters(config: TreeTrainConfig) -> dict[str, object]:
    common: dict[str, object] = {
        "class_weight": config.class_weight,
        "n_estimators": config.n_estimators,
        "random_state": config.seed,
        "n_jobs": 1,
    }
    if config.experiment == "E2":
        common.update(
            {
                "max_depth": config.max_depth,
                "min_samples_leaf": config.min_samples_leaf,
                "max_features": config.max_features,
            }
        )
    else:
        common.update(
            {
                "objective": "binary",
                "learning_rate": config.learning_rate,
                "num_leaves": config.num_leaves,
                "max_depth": -1,
                "min_child_samples": config.min_child_samples,
                "subsample": config.subsample,
                "colsample_bytree": config.colsample_bytree,
                "reg_lambda": config.reg_lambda,
                "deterministic": True,
                "force_col_wise": True,
            }
        )
    return common


def _tree_config_hash(config: TreeTrainConfig) -> str:
    payload = {
        "experiment": config.experiment,
        "seed": config.seed,
        "n_splits": config.n_splits,
        "threshold_selection": config.threshold_selection,
        "reference_precision": config.reference_precision,
        "hyperparameters": _tree_hyperparameters(config),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:12]


def _tree_model_version(config: TreeTrainConfig, git_commit: str | None) -> str:
    prefix = "rf" if config.experiment == "E2" else "lgbm"
    commit = (git_commit or "unknown")[:8]
    return f"{prefix}-{commit}-{_tree_config_hash(config)}"


def _library_versions() -> dict[str, str]:
    import lightgbm
    import shap

    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "lightgbm": lightgbm.__version__,
        "joblib": joblib.__version__,
        "shap": shap.__version__,
    }


def _validate_e1_parity(
    e1_config: dict[str, object],
    *,
    dataset: UciDataset,
    splits: Sequence[FoldSplit],
    split_fingerprint: str,
    seed: int,
) -> None:
    expected_fields = {
        "group_key": "Auction_ID",
        "split_strategy": "GroupKFold",
        "n_splits": len(splits),
        "seed": seed,
        "feature_names": list(dataset.feature_names),
        "excluded_columns": [*UCI_ID_COLUMNS, UCI_LABEL_COLUMN],
    }
    for field, expected in expected_fields.items():
        actual = e1_config.get(field)
        if actual != expected:
            raise ValueError(
                f"E1 split/config parity mismatch for {field}: expected {expected!r}, "
                f"found {actual!r}"
            )
    e1_fingerprint = e1_config.get("split_fingerprint_sha256")
    if e1_fingerprint != split_fingerprint:
        raise ValueError(
            "E1 split fingerprint mismatch: "
            f"expected {e1_fingerprint!r}, found {split_fingerprint!r}"
        )


def _format_tree_metrics_row(
    *,
    config: TreeTrainConfig,
    model_version: str,
    scope: str,
    train_rows: int | None,
    val_rows: int | None,
    val_auctions: int | None,
    val_positives: int | None,
    positive_rate: float | None,
    metrics: _BinaryMetrics,
    recall_at_reference_precision: float,
    train_seconds: float | None,
    threshold: float,
    dataset_sha256: str,
    git_commit: str | None,
    config_hash: str,
    library_versions: str,
) -> dict[str, str]:
    return {
        "experiment_id": config.experiment,
        "model": TREE_EXPERIMENTS[config.experiment],
        "model_version": model_version,
        "experiment": config.experiment,
        "modelVersion": model_version,
        "scope": scope,
        "n_splits": str(config.n_splits),
        "train_rows": "" if train_rows is None else str(train_rows),
        "val_rows": "" if val_rows is None else str(val_rows),
        "val_auctions": "" if val_auctions is None else str(val_auctions),
        "val_positives": "" if val_positives is None else str(val_positives),
        "positive_rate": _fmt_float(positive_rate),
        "threshold": _fmt_float(threshold),
        "pr_auc": _fmt_float(metrics.pr_auc),
        "roc_auc": _fmt_float(metrics.roc_auc),
        "precision": _fmt_float(metrics.precision),
        "recall": _fmt_float(metrics.recall),
        "f1": _fmt_float(metrics.f1),
        "tp": "" if val_rows is None else str(metrics.tp),
        "fp": "" if val_rows is None else str(metrics.fp),
        "tn": "" if val_rows is None else str(metrics.tn),
        "fn": "" if val_rows is None else str(metrics.fn),
        "tuned_threshold": _fmt_float(threshold),
        "tuned_precision": _fmt_float(metrics.precision),
        "tuned_recall": _fmt_float(metrics.recall),
        "tuned_f1": _fmt_float(metrics.f1),
        "reference_precision": _fmt_float(config.reference_precision),
        "recall_at_reference_precision": _fmt_float(recall_at_reference_precision),
        "train_seconds": _fmt_float(train_seconds),
        "class_weight": config.class_weight,
        "seed": str(config.seed),
        "dataset_sha256": dataset_sha256,
        "git_commit": git_commit or "",
        "commit_hash": git_commit or "",
        "config_hash": config_hash,
        "data_manifest_hash": dataset_sha256,
        "library_versions": library_versions,
    }


def _aggregate_tree_metrics(
    metrics: Sequence[_BinaryMetrics],
    *,
    recall_at_precision: Sequence[float],
    train_seconds: Sequence[float],
) -> tuple[_BinaryMetrics, _BinaryMetrics, float, float, float, float]:
    mean = _BinaryMetrics(
        pr_auc=statistics.fmean(v.pr_auc for v in metrics),
        roc_auc=statistics.fmean(v.roc_auc for v in metrics),
        precision=statistics.fmean(v.precision for v in metrics),
        recall=statistics.fmean(v.recall for v in metrics),
        f1=statistics.fmean(v.f1 for v in metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    std = _BinaryMetrics(
        pr_auc=statistics.stdev(v.pr_auc for v in metrics),
        roc_auc=statistics.stdev(v.roc_auc for v in metrics),
        precision=statistics.stdev(v.precision for v in metrics),
        recall=statistics.stdev(v.recall for v in metrics),
        f1=statistics.stdev(v.f1 for v in metrics),
        tp=0,
        fp=0,
        tn=0,
        fn=0,
    )
    return (
        mean,
        std,
        statistics.fmean(recall_at_precision),
        statistics.stdev(recall_at_precision),
        statistics.fmean(train_seconds),
        statistics.stdev(train_seconds),
    )


def evaluate_tree_experiment(
    dataset: UciDataset,
    config: TreeTrainConfig,
    *,
    e1_config: dict[str, object],
    e1_predictions_path: Path | None = None,
    git_commit: str | None = None,
) -> TreeRunResult:
    """Evaluate RF or LightGBM with the exact E1 GroupKFold assignments."""
    resolved_commit = git_commit if git_commit is not None else _detect_git_commit()
    if e1_predictions_path is None:
        splits = build_group_splits(
            dataset.auction_ids,
            [int(v) for v in dataset.labels],
            n_splits=config.n_splits,
        )
    else:
        splits = build_splits_from_e1_predictions(
            dataset,
            e1_predictions_path,
            n_splits=config.n_splits,
        )
    split_fingerprint = compute_split_fingerprint(
        dataset.record_ids,
        dataset.auction_ids,
        splits,
    )
    _validate_e1_parity(
        e1_config,
        dataset=dataset,
        splits=splits,
        split_fingerprint=split_fingerprint,
        seed=config.seed,
    )

    n_rows = len(dataset.labels)
    oof_probs = np.zeros(n_rows, dtype=np.float64)
    runtime_probs = np.zeros(n_rows, dtype=np.float64)
    runtime_features = dataset.features.copy()
    runtime_features[:, FEATURE_NAMES.index("successive_outbidding")] = np.nan
    fold_metrics: list[_BinaryMetrics] = []
    fold_recall_at_precision: list[float] = []
    fold_train_seconds: list[float] = []

    for split in splits:
        train_idx = np.asarray(split.train_indices, dtype=np.int64)
        val_idx = np.asarray(split.val_indices, dtype=np.int64)
        pipeline = build_tree_pipeline(config)
        started = time.perf_counter()
        pipeline.fit(dataset.features[train_idx], dataset.labels[train_idx])
        fold_train_seconds.append(time.perf_counter() - started)
        oof_probs[val_idx] = np.asarray(
            pipeline.predict_proba(dataset.features[val_idx])[:, 1],
            dtype=np.float64,
        )
        runtime_probs[val_idx] = np.asarray(
            pipeline.predict_proba(runtime_features[val_idx])[:, 1],
            dtype=np.float64,
        )

    selected_threshold = find_best_f1_threshold(dataset.labels, oof_probs)
    for split in splits:
        val_idx = np.asarray(split.val_indices, dtype=np.int64)
        y_val = dataset.labels[val_idx]
        val_probs = oof_probs[val_idx]
        fold_metrics.append(compute_binary_metrics(y_val, val_probs, threshold=selected_threshold))
        fold_recall_at_precision.append(
            find_recall_at_precision(
                y_val,
                val_probs,
                reference_precision=config.reference_precision,
            )
        )

    oof_metrics = compute_binary_metrics(
        dataset.labels,
        oof_probs,
        threshold=selected_threshold,
    )
    runtime_metrics = compute_binary_metrics(
        dataset.labels,
        runtime_probs,
        threshold=selected_threshold,
    )
    oof_recall_at_precision = find_recall_at_precision(
        dataset.labels,
        oof_probs,
        reference_precision=config.reference_precision,
    )
    runtime_recall_at_precision = find_recall_at_precision(
        dataset.labels,
        runtime_probs,
        reference_precision=config.reference_precision,
    )

    model_version = _tree_model_version(config, resolved_commit)
    config_hash = _tree_config_hash(config)
    library_versions = json.dumps(_library_versions(), sort_keys=True, separators=(",", ":"))
    metrics_rows: list[dict[str, str]] = []
    for split, metrics, recall_at_precision, train_seconds in zip(
        splits,
        fold_metrics,
        fold_recall_at_precision,
        fold_train_seconds,
        strict=True,
    ):
        val_pos = int(np.sum(dataset.labels[np.asarray(split.val_indices)] == 1))
        metrics_rows.append(
            _format_tree_metrics_row(
                config=config,
                model_version=model_version,
                scope=f"fold_{split.fold}",
                train_rows=len(split.train_indices),
                val_rows=len(split.val_indices),
                val_auctions=len(split.val_auction_ids),
                val_positives=val_pos,
                positive_rate=val_pos / len(split.val_indices),
                metrics=metrics,
                recall_at_reference_precision=recall_at_precision,
                train_seconds=train_seconds,
                threshold=selected_threshold,
                dataset_sha256=dataset.dataset_sha256,
                git_commit=resolved_commit,
                config_hash=config_hash,
                library_versions=library_versions,
            )
        )

    total_positives = int(np.sum(dataset.labels == 1))
    metrics_rows.append(
        _format_tree_metrics_row(
            config=config,
            model_version=model_version,
            scope="oof_overall",
            train_rows=n_rows,
            val_rows=n_rows,
            val_auctions=len(set(dataset.auction_ids)),
            val_positives=total_positives,
            positive_rate=total_positives / n_rows,
            metrics=oof_metrics,
            recall_at_reference_precision=oof_recall_at_precision,
            train_seconds=statistics.fmean(fold_train_seconds),
            threshold=selected_threshold,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
            config_hash=config_hash,
            library_versions=library_versions,
        )
    )

    mean, std, recall_mean, recall_std, train_mean, train_std = _aggregate_tree_metrics(
        fold_metrics,
        recall_at_precision=fold_recall_at_precision,
        train_seconds=fold_train_seconds,
    )
    metrics_rows.append(
        _format_tree_metrics_row(
            config=config,
            model_version=model_version,
            scope="fold_mean",
            train_rows=None,
            val_rows=None,
            val_auctions=None,
            val_positives=None,
            positive_rate=None,
            metrics=mean,
            recall_at_reference_precision=recall_mean,
            train_seconds=train_mean,
            threshold=selected_threshold,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
            config_hash=config_hash,
            library_versions=library_versions,
        )
    )
    metrics_rows.append(
        _format_tree_metrics_row(
            config=config,
            model_version=model_version,
            scope="fold_std",
            train_rows=None,
            val_rows=None,
            val_auctions=None,
            val_positives=None,
            positive_rate=None,
            metrics=std,
            recall_at_reference_precision=recall_std,
            train_seconds=train_std,
            threshold=selected_threshold,
            dataset_sha256=dataset.dataset_sha256,
            git_commit=resolved_commit,
            config_hash=config_hash,
            library_versions=library_versions,
        )
    )

    prediction_rows: list[dict[str, str]] = []
    for idx in range(n_rows):
        prob = float(oof_probs[idx])
        prediction_rows.append(
            {
                "experiment": config.experiment,
                "model": TREE_EXPERIMENTS[config.experiment],
                "modelVersion": model_version,
                "record_id": dataset.record_ids[idx],
                "auction_id": dataset.auction_ids[idx],
                "bidder_id": dataset.bidder_ids[idx],
                "fold": str(int(np.argmax([idx in split.val_indices for split in splits])) + 1),
                "y_true": str(int(dataset.labels[idx])),
                "y_prob": f"{prob:.8f}",
                "y_pred_05": "1" if prob >= DEFAULT_THRESHOLD else "0",
                "y_pred_tuned": "1" if prob >= selected_threshold else "0",
                "y_pred": "1" if prob >= selected_threshold else "0",
            }
        )

    full_pipeline = build_tree_pipeline(config)
    full_pipeline.fit(dataset.features, dataset.labels)
    runtime_compatibility = _runtime_compatibility_metadata()
    runtime_compatibility["runtime_simulated"] = {
        "successive_outbidding": "set_to_null_then_median_imputed",
        "threshold": selected_threshold,
        "pr_auc": round(
            float(average_precision_score(dataset.labels, runtime_probs)),
            6,
        ),
        "roc_auc": round(float(roc_auc_score(dataset.labels, runtime_probs)), 6),
        "precision": round(runtime_metrics.precision, 6),
        "recall": round(runtime_metrics.recall, 6),
        "f1": round(runtime_metrics.f1, 6),
        "recall_at_reference_precision": round(runtime_recall_at_precision, 6),
    }

    config_payload: dict[str, object] = {
        "experiment": config.experiment,
        "model": TREE_EXPERIMENTS[config.experiment],
        "model_version": model_version,
        "config_hash": config_hash,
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
        "hyperparameters": _tree_hyperparameters(config),
        "threshold_selection": {
            "strategy": config.threshold_selection,
            "scope": "all_out_of_fold_predictions",
            "selected_threshold": round(selected_threshold, 6),
            "reference_precision": config.reference_precision,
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
            "pr_auc_mean": round(mean.pr_auc, 6),
            "pr_auc_std": round(std.pr_auc, 6),
            "roc_auc_mean": round(mean.roc_auc, 6),
            "roc_auc_std": round(std.roc_auc, 6),
            "f1_mean": round(mean.f1, 6),
            "f1_std": round(std.f1, 6),
            "train_seconds_mean": round(train_mean, 6),
            "train_seconds_std": round(train_std, 6),
        },
        "oof_summary": {
            "pr_auc": round(oof_metrics.pr_auc, 6),
            "roc_auc": round(oof_metrics.roc_auc, 6),
            "threshold": round(selected_threshold, 6),
            "precision": round(oof_metrics.precision, 6),
            "recall": round(oof_metrics.recall, 6),
            "f1": round(oof_metrics.f1, 6),
            "recall_at_reference_precision": round(oof_recall_at_precision, 6),
        },
        "runtime_simulated_summary": runtime_compatibility["runtime_simulated"],
        "runtime_compatibility": runtime_compatibility,
        "library_versions": _library_versions(),
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "git_commit": resolved_commit,
    }

    return TreeRunResult(
        experiment=config.experiment,
        model_name=TREE_EXPERIMENTS[config.experiment],
        model_version=model_version,
        config_hash=config_hash,
        metrics_rows=metrics_rows,
        prediction_rows=prediction_rows,
        config_payload=config_payload,
        splits=splits,
        full_pipeline=full_pipeline,
        oof_probabilities=oof_probs,
        runtime_simulated_probabilities=runtime_probs,
        selected_threshold=selected_threshold,
    )


def _write_tree_outputs(
    result: TreeRunResult,
    metrics_output_path: Path,
    predictions_output_path: Path,
    config_output_path: Path,
) -> None:
    metrics_output_path.parent.mkdir(parents=True, exist_ok=True)
    with metrics_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=TREE_METRICS_CSV_FIELDNAMES,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(result.metrics_rows)

    predictions_output_path.parent.mkdir(parents=True, exist_ok=True)
    with predictions_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=TREE_PREDICTIONS_CSV_FIELDNAMES,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(result.prediction_rows)

    config_output_path.parent.mkdir(parents=True, exist_ok=True)
    config_output_path.write_text(
        json.dumps(result.config_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def run_tree_experiment(
    csv_path: Path,
    metrics_output_path: Path,
    predictions_output_path: Path,
    config_output_path: Path,
    e1_config_path: Path,
    *,
    config: TreeTrainConfig,
    e1_predictions_path: Path | None = None,
    git_commit: str | None = None,
) -> TreeRunResult:
    """Load UCI data, verify E1 fold parity, evaluate E2/E3, and persist outputs."""
    dataset = load_uci_dataset(csv_path)
    e1_payload = json.loads(e1_config_path.read_text(encoding="utf-8"))
    if not isinstance(e1_payload, dict):
        raise ValueError("E1 config must contain a JSON object")
    result = evaluate_tree_experiment(
        dataset,
        config,
        e1_config=e1_payload,
        e1_predictions_path=e1_predictions_path,
        git_commit=git_commit,
    )
    _write_tree_outputs(
        result,
        metrics_output_path,
        predictions_output_path,
        config_output_path,
    )
    return result


def _clean_process_reload_check(
    artifact_path: Path,
    sample_features: NDArray[np.float64],
) -> tuple[bool, list[float]]:
    """Reload a joblib artifact in a clean interpreter and compare probabilities."""
    expected = joblib.load(artifact_path).predict_proba(sample_features)[:, 1]
    script = (
        "import json,sys; "
        "import joblib,numpy as np; "
        "model=joblib.load(sys.argv[1]); "
        "x=np.asarray(json.loads(sys.argv[2]),dtype=np.float64); "
        "print(json.dumps(model.predict_proba(x)[:,1].tolist()))"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(artifact_path),
            json.dumps(sample_features.tolist()),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    actual = np.asarray(json.loads(completed.stdout), dtype=np.float64)
    actual_list = cast(list[float], actual.tolist())
    return bool(np.allclose(expected, actual, rtol=1e-8, atol=1e-10)), actual_list


def _measure_inference_latency(
    pipeline: Pipeline,
    sample_features: NDArray[np.float64],
    *,
    iterations: int = 1000,
) -> dict[str, float]:
    durations_ms: list[float] = []
    row = sample_features[:1]
    for _ in range(iterations):
        started = time.perf_counter_ns()
        pipeline.predict_proba(row)
        durations_ms.append((time.perf_counter_ns() - started) / 1_000_000.0)
    ordered = sorted(durations_ms)
    median = statistics.median(ordered)
    p95_index = min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)
    return {"median_ms": median, "p95_ms": ordered[p95_index]}


def _shap_compatibility(pipeline: Pipeline, sample_features: NDArray[np.float64]) -> bool:
    import shap

    model = pipeline.named_steps["model"]
    transformed = pipeline[:-1].transform(sample_features)
    explainer = shap.TreeExplainer(model)
    explainer(transformed)
    return True


def _format_model_card(
    *,
    result: TreeRunResult,
    dataset: UciDataset,
    metadata: dict[str, object],
) -> str:
    oof = cast(dict[str, object], result.config_payload["oof_summary"])
    runtime = cast(dict[str, object], result.config_payload["runtime_simulated_summary"])
    runtime_compatibility = cast(
        dict[str, object],
        result.config_payload["runtime_compatibility"],
    )
    latency = cast(dict[str, float], metadata["inference_latency_ms"])
    return "\n".join(
        [
            f"# {result.model_name} model card",
            "",
            f"- Model version: `{result.model_version}`",
            f"- Experiment: `{result.experiment}`",
            f"- Data: `data/uci_shill_bidding.csv` ({len(dataset.labels)} rows)",
            "",
            "## Purpose and scope",
            "",
            "Offline fraud-model comparison for UCI Shill Bidding. This model is not",
            "validated for direct runtime inference because UCI units and runtime v1",
            "availability differ.",
            "",
            "## Evaluation",
            "",
            "- Split: 5-fold `GroupKFold` by `Auction_ID` with E1 fingerprint parity.",
            f"- OOF PR-AUC: `{oof['pr_auc']}`",
            f"- OOF ROC-AUC: `{oof['roc_auc']}`",
            f"- OOF precision/recall/F1: `{oof['precision']}` / `{oof['recall']}` / `{oof['f1']}`",
            f"- Operating threshold: `{oof['threshold']}` selected by OOF max-F1.",
            "",
            "## Runtime compatibility",
            "",
            "- `runtime_compatible`: "
            f"`{runtime_compatibility['compatible_for_direct_runtime_inference']}`",
            f"- Reason: {runtime_compatibility['reason']}",
            "- `successive_outbidding` is null in runtime v1. The runtime-simulated",
            "  evaluation sets it to null and uses the fold-local median imputer.",
            f"- Runtime-simulated OOF PR-AUC: `{runtime['pr_auc']}`",
            f"- Runtime-simulated OOF ROC-AUC: `{runtime['roc_auc']}`",
            f"- Runtime-simulated OOF precision/recall/F1: `{runtime['precision']}` / "
            f"`{runtime['recall']}` / `{runtime['f1']}`",
            f"- `shap_compatible`: `{metadata['shap_compatible']}`",
            "",
            "## Features",
            "",
            "The model uses the 9 canonical features in `app/fraud/features.py` order:",
            "",
            *[f"- `{name}`" for name in dataset.feature_names],
            "",
            "## Limitations and risks",
            "",
            "- UCI is offline auction data, not production auction telemetry.",
            "- Unit/scale mismatches exist for several runtime features.",
            "- Runtime v1 provides no successive-outbidding signal.",
            "- Class imbalance, distribution shift, and threshold transfer risk remain.",
            "- This artifact is for offline comparison; F15/F17 must honor the",
            "  `runtime_compatible` flag and fall back to rules when false.",
            "",
            "## Artifact verification",
            "",
            f"- Clean-process reload: `{metadata['clean_process_reload']}`",
            f"- Artifact size: `{metadata['artifact_size_bytes']}` bytes",
            f"- Median/p95 one-row latency: `{latency['median_ms']}` / `{latency['p95_ms']}` ms",
            "",
        ]
    )


def export_tree_artifact(
    result: TreeRunResult,
    dataset: UciDataset,
    *,
    models_dir: Path,
) -> tuple[Path, Path, Path]:
    """Persist joblib artifact, metadata sidecar, and model card."""
    models_dir.mkdir(parents=True, exist_ok=True)
    artifact_path = models_dir / f"{result.model_version}.joblib"
    metadata_path = models_dir / f"{result.model_version}.metadata.json"
    card_path = models_dir / f"{result.model_version}.model_card.md"

    joblib.dump(result.full_pipeline, artifact_path, compress=3)
    sample = dataset.features[:3]
    clean_reload, _ = _clean_process_reload_check(artifact_path, sample)
    if not clean_reload:
        raise RuntimeError("Clean-process joblib reload predictions did not match")

    shap_compatible = _shap_compatibility(result.full_pipeline, sample)
    latency = _measure_inference_latency(result.full_pipeline, sample)
    artifact_size = artifact_path.stat().st_size
    runtime_compatibility = cast(
        dict[str, object],
        result.config_payload["runtime_compatibility"],
    )
    metadata: dict[str, object] = {
        "modelVersion": result.model_version,
        "experiment": result.experiment,
        "model": result.model_name,
        "artifact_path": artifact_path.as_posix(),
        "feature_names": list(dataset.feature_names),
        "feature_dtypes": ["float64"] * len(dataset.feature_names),
        "missing_value_handling": "SimpleImputer(strategy='median')",
        "threshold": result.selected_threshold,
        "threshold_selection": "oof_max_f1",
        "seed": result.config_payload["seed"],
        "commit": result.config_payload["git_commit"],
        "config_hash": result.config_hash,
        "data_manifest_hash": dataset.dataset_sha256,
        "library_versions": result.config_payload["library_versions"],
        "metrics": result.config_payload["oof_summary"],
        "runtime_simulated_metrics": result.config_payload["runtime_simulated_summary"],
        "runtime_compatible": runtime_compatibility["compatible_for_direct_runtime_inference"],
        "runtime_compatible_reason": runtime_compatibility["reason"],
        "shap_compatible": shap_compatible,
        "clean_process_reload": clean_reload,
        "inference_latency_ms": latency,
        "artifact_size_bytes": artifact_size,
    }
    metadata_path.write_text(
        json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    card_path.write_text(
        _format_model_card(result=result, dataset=dataset, metadata=metadata),
        encoding="utf-8",
    )
    return artifact_path, metadata_path, card_path


COMPARISON_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment",
    "model",
    "modelVersion",
    "pr_auc",
    "roc_auc",
    "precision",
    "recall",
    "f1",
    "threshold",
)


def write_comparison(
    e1_metrics_path: Path,
    tree_metrics_paths: Sequence[Path],
    comparison_output_path: Path,
) -> None:
    """Write an E1/E2/E3 OOF comparison table."""
    rows: list[dict[str, str]] = []
    with e1_metrics_path.open("r", encoding="utf-8", newline="") as handle:
        e1_rows = list(csv.DictReader(handle))
    e1_oof = next(row for row in e1_rows if row["scope"] == "oof_overall")
    rows.append(
        {
            "experiment": "E1",
            "model": e1_oof["model"],
            "modelVersion": e1_oof["model_version"],
            "pr_auc": e1_oof["pr_auc"],
            "roc_auc": e1_oof["roc_auc"],
            "precision": e1_oof["precision"],
            "recall": e1_oof["recall"],
            "f1": e1_oof["f1"],
            "threshold": e1_oof["threshold"],
        }
    )
    for path in tree_metrics_paths:
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            tree_rows = list(csv.DictReader(handle))
        oof = next(row for row in tree_rows if row["scope"] == "oof_overall")
        rows.append(
            {
                "experiment": oof["experiment"],
                "model": oof["model"],
                "modelVersion": oof["modelVersion"],
                "pr_auc": oof["pr_auc"],
                "roc_auc": oof["roc_auc"],
                "precision": oof["precision"],
                "recall": oof["recall"],
                "f1": oof["f1"],
                "threshold": oof["threshold"],
            }
        )

    comparison_output_path.parent.mkdir(parents=True, exist_ok=True)
    with comparison_output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=COMPARISON_CSV_FIELDNAMES,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)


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


def _tree_cli(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Train E2 Random Forest or E3 LightGBM on UCI Shill Bidding."
    )
    parser.add_argument("experiment", choices=["e2", "e3"])
    parser.add_argument("--data", type=Path, required=True, help="Path to UCI CSV")
    parser.add_argument("--out", type=Path, required=True, help="Results directory")
    parser.add_argument(
        "--models",
        type=Path,
        default=Path("models"),
        help="Artifact directory (default: ai-service/models)",
    )
    parser.add_argument(
        "--e1-config",
        type=Path,
        default=Path("../results/fraud_e1_config.json"),
    )
    parser.add_argument(
        "--e1-predictions",
        type=Path,
        default=Path("../results/fraud_e1_predictions.csv"),
    )
    parser.add_argument(
        "--e1-metrics",
        type=Path,
        default=Path("../results/fraud_e1.csv"),
    )
    parser.add_argument(
        "--comparison",
        type=Path,
        default=Path("../results/fraud_e1_e2_e3_comparison.csv"),
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--n-splits", type=int, default=DEFAULT_N_SPLITS)
    parser.add_argument("--git-commit", type=str, default=None)
    args = parser.parse_args(argv)

    experiment: TreeExperiment = "E2" if args.experiment == "e2" else "E3"
    config = TreeTrainConfig(
        experiment=experiment,
        seed=args.seed,
        n_splits=args.n_splits,
    )
    prefix = "e2" if experiment == "E2" else "e3"
    metrics_path = args.out / f"fraud_{prefix}.csv"
    predictions_path = args.out / f"fraud_{prefix}_predictions.csv"
    config_path = args.out / f"fraud_{prefix}_config.json"
    result = run_tree_experiment(
        args.data,
        metrics_path,
        predictions_path,
        config_path,
        args.e1_config,
        config=config,
        e1_predictions_path=args.e1_predictions,
        git_commit=args.git_commit,
    )
    export_tree_artifact(result, load_uci_dataset(args.data), models_dir=args.models)
    write_comparison(
        args.e1_metrics,
        [args.out / "fraud_e2.csv", args.out / "fraud_e3.csv"],
        args.comparison,
    )
    oof = cast(dict[str, object], result.config_payload["oof_summary"])
    print(
        f"{experiment} training complete: modelVersion={result.model_version} "
        f"pr_auc={oof['pr_auc']} roc_auc={oof['roc_auc']} "
        f"threshold={oof['threshold']}"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv_list = list(argv) if argv is not None else sys.argv[1:]
    if argv_list and argv_list[0] in {"e2", "e3"}:
        return _tree_cli(argv_list)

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
    args = parser.parse_args(argv_list)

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
