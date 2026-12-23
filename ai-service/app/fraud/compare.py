"""Fair E1-E4 comparison for UCI Shill Bidding."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import platform
import random
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import joblib
import lightgbm
import numpy as np
import shap
import sklearn
from numpy.typing import NDArray
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.pipeline import Pipeline

from app.fraud.features import FEATURE_NAMES, UCI_ID_COLUMNS, UCI_LABEL_COLUMN
from app.fraud.reasons import SHAP_REASON_BY_FEATURE
from app.fraud.train import (
    DEFAULT_N_SPLITS,
    DEFAULT_SEED,
    E1_MODEL_VERSION,
    FoldSplit,
    TrainConfig,
    TreeTrainConfig,
    UciDataset,
    build_lr_pipeline,
    build_splits_from_e1_predictions,
    build_tree_pipeline,
    compute_binary_metrics,
    compute_split_fingerprint,
    find_best_f1_threshold,
    load_uci_dataset,
)

Experiment = Literal["E1", "E2", "E3"]
FeatureMode = Literal["full", "runtime"]

E1_MODEL_NAME = "logistic_regression"
E2_MODEL_NAME = "random_forest"
E3_MODEL_NAME = "lightgbm"
E2_MODEL_VERSION = "rf-3e24ffb-f23a8d4e33c2"
E3_MODEL_VERSION = "lgbm-3e24ffb-fa619d1d6b9f"
DEFAULT_INNER_N_SPLITS = 3
DEFAULT_N_ESTIMATORS = 300
THRESHOLD_STRATEGY = "validation_max_f1"
SHAP_SAMPLE_COUNTS = {"tp": 3, "fp": 2, "fn": 2, "tn": 2}

RESULT_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment",
    "model",
    "modelVersion",
    "fold",
    "scope",
    "feature_mode",
    "record_type",
    "train_rows",
    "validation_rows",
    "test_rows",
    "test_auctions",
    "positive_rate",
    "threshold",
    "artifact_threshold",
    "threshold_delta",
    "threshold_selection",
    "pr_auc",
    "roc_auc",
    "precision",
    "recall",
    "f1",
    "tp",
    "fp",
    "tn",
    "fn",
    "seed",
    "n_splits",
    "inner_n_splits",
    "commit_hash",
    "config_hash",
    "data_manifest_hash",
    "library_versions",
    "reproducibility_verified",
    "shap_compatible",
    "shap_stable",
    "additivity_ok",
    "reason_mapping_valid",
    "id_columns_present",
    "positive_contribution_count",
    "sample_key",
    "record_id",
    "auction_id",
    "bidder_id",
    "y_true",
    "probability",
    "top_features",
    "shap_values",
    "reason_codes",
    "reason_mode",
    "artifact_validation_issues",
)

COMPARISON_CSV_FIELDNAMES: tuple[str, ...] = (
    "feature_mode",
    "metric",
    "model_a",
    "model_b",
    "mean_difference",
    "fold_std",
    "conclusion",
)

SHAP_CSV_FIELDNAMES: tuple[str, ...] = (
    "experiment",
    "model",
    "modelVersion",
    "sample_key",
    "record_id",
    "auction_id",
    "bidder_id",
    "fold",
    "y_true",
    "fold_prediction",
    "fold_threshold",
    "probability",
    "top_features",
    "shap_values",
    "reason_codes",
    "positive_contribution_count",
    "additivity_error",
    "additivity_ok",
    "shap_stable",
    "reason_mapping_valid",
    "id_columns_present",
    "reason_mode",
    "seed",
    "commit_hash",
    "data_manifest_hash",
)


@dataclass(frozen=True)
class ComparisonConfig:
    seed: int = DEFAULT_SEED
    n_splits: int = DEFAULT_N_SPLITS
    inner_n_splits: int = DEFAULT_INNER_N_SPLITS
    n_estimators: int = DEFAULT_N_ESTIMATORS

    def __post_init__(self) -> None:
        if self.n_splits < 2:
            raise ValueError("n_splits must be at least 2")
        if self.inner_n_splits < 2:
            raise ValueError("inner_n_splits must be at least 2")
        if self.n_estimators < 10:
            raise ValueError("n_estimators must be at least 10")


@dataclass(frozen=True)
class FoldEvaluation:
    experiment: Experiment
    feature_mode: FeatureMode
    fold: int
    train_indices: tuple[int, ...]
    test_indices: tuple[int, ...]
    y_true: NDArray[np.int64]
    probabilities: NDArray[np.float64]
    threshold: float
    validation_rows: int


@dataclass(frozen=True)
class ArtifactRecord:
    experiment: Experiment
    model_version: str
    threshold: float
    shap_compatible: bool
    runtime_compatible: bool
    pipeline: Pipeline
    issues: tuple[str, ...]


@dataclass(frozen=True)
class ComparisonPayload:
    result_rows: list[dict[str, str]]
    comparison_rows: list[dict[str, str]]
    e4_rows: list[dict[str, str]]
    shap_rows: list[dict[str, str]]
    config_payload: dict[str, object]
    fold_evaluations: tuple[FoldEvaluation, ...]
    bug_log: str


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    commit = result.stdout.strip()
    if not commit:
        raise RuntimeError("git rev-parse HEAD returned an empty commit")
    return commit


def _library_versions() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "lightgbm": lightgbm.__version__,
        "joblib": joblib.__version__,
        "shap": shap.__version__,
    }


def _config_hash(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _format_float(value: float) -> str:
    return f"{value:.12g}"


def _format_int(value: int) -> str:
    return str(value)


def _feature_matrix(dataset: UciDataset, feature_mode: FeatureMode) -> NDArray[np.float64]:
    features = dataset.features.copy()
    if feature_mode == "runtime":
        features[:, FEATURE_NAMES.index("successive_outbidding")] = np.nan
    return features


def _build_pipeline(experiment: Experiment, config: ComparisonConfig) -> Pipeline:
    if experiment == "E1":
        return build_lr_pipeline(
            TrainConfig(
                seed=config.seed,
                n_splits=config.n_splits,
                class_weight="balanced",
            )
        )
    tree_config = TreeTrainConfig(
        experiment=experiment,
        seed=config.seed,
        n_splits=config.n_splits,
        class_weight="balanced",
        n_estimators=config.n_estimators,
    )
    return build_tree_pipeline(tree_config)


def _stable_group_splits(
    auction_ids: Sequence[str],
    labels: Sequence[int],
    *,
    n_splits: int,
) -> tuple[FoldSplit, ...]:
    """GroupKFold with an explicit, platform-independent tie order for group sizes."""
    if len(auction_ids) != len(labels):
        raise ValueError("Auction IDs and labels must have the same length")
    counts = Counter(auction_ids)
    if n_splits < 2 or len(counts) < n_splits:
        raise ValueError(f"Need at least {n_splits} unique Auction_ID groups")
    fold_sizes = [0] * n_splits
    assignment: dict[str, int] = {}
    for auction_id in sorted(counts, key=lambda key: (-counts[key], key)):
        fold_index = min(range(n_splits), key=fold_sizes.__getitem__)
        assignment[auction_id] = fold_index
        fold_sizes[fold_index] += counts[auction_id]

    splits: list[FoldSplit] = []
    for fold_index in range(n_splits):
        validation = tuple(
            index
            for index, auction_id in enumerate(auction_ids)
            if assignment[auction_id] == fold_index
        )
        training = tuple(
            index
            for index, auction_id in enumerate(auction_ids)
            if assignment[auction_id] != fold_index
        )
        if {labels[index] for index in training} != {0, 1}:
            raise ValueError(f"Fold {fold_index + 1} training split is missing a binary class")
        if {labels[index] for index in validation} != {0, 1}:
            raise ValueError(f"Fold {fold_index + 1} validation split is missing a binary class")
        splits.append(
            FoldSplit(
                fold=fold_index + 1,
                train_indices=training,
                val_indices=validation,
                val_auction_ids=tuple(sorted({auction_ids[index] for index in validation})),
            )
        )
    return tuple(splits)


def _select_validation_threshold(
    dataset: UciDataset,
    feature_mode: FeatureMode,
    experiment: Experiment,
    outer_train_indices: tuple[int, ...],
    config: ComparisonConfig,
) -> float:
    features = _feature_matrix(dataset, feature_mode)
    local_auctions = [dataset.auction_ids[index] for index in outer_train_indices]
    local_labels = [int(dataset.labels[index]) for index in outer_train_indices]
    local_splits = _stable_group_splits(
        local_auctions,
        local_labels,
        n_splits=config.inner_n_splits,
    )
    inner_probabilities = np.zeros(len(outer_train_indices), dtype=np.float64)
    for split in local_splits:
        inner_train = np.asarray(split.train_indices, dtype=np.int64)
        inner_validation = np.asarray(split.val_indices, dtype=np.int64)
        pipeline = _build_pipeline(experiment, config)
        pipeline.fit(
            features[np.asarray(outer_train_indices)[inner_train]],
            dataset.labels[np.asarray(outer_train_indices)[inner_train]],
        )
        inner_probabilities[inner_validation] = np.asarray(
            pipeline.predict_proba(features[np.asarray(outer_train_indices)[inner_validation]])[
                :, 1
            ],
            dtype=np.float64,
        )
    return find_best_f1_threshold(
        np.asarray(local_labels, dtype=np.int64),
        inner_probabilities,
    )


def _pooled_metrics(
    y_true: NDArray[np.int64],
    probabilities: NDArray[np.float64],
    thresholds: NDArray[np.float64],
) -> dict[str, float | int]:
    predictions = (probabilities >= thresholds).astype(np.int64)
    tn, fp, fn, tp = (
        int(value) for value in confusion_matrix(y_true, predictions, labels=[0, 1]).ravel()
    )
    return {
        "pr_auc": float(average_precision_score(y_true, probabilities)),
        "roc_auc": float(roc_auc_score(y_true, probabilities)),
        "precision": float(precision_score(y_true, predictions, zero_division=0)),
        "recall": float(recall_score(y_true, predictions, zero_division=0)),
        "f1": float(f1_score(y_true, predictions, zero_division=0)),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def evaluate_model(
    dataset: UciDataset,
    experiment: Experiment,
    feature_mode: FeatureMode,
    *,
    splits: Sequence[FoldSplit],
    config: ComparisonConfig,
) -> tuple[FoldEvaluation, ...]:
    features = _feature_matrix(dataset, feature_mode)
    evaluations: list[FoldEvaluation] = []
    for split in splits:
        fold = split.fold
        train_indices = split.train_indices
        test_indices = split.val_indices
        threshold = _select_validation_threshold(
            dataset,
            feature_mode,
            experiment,
            train_indices,
            config,
        )
        pipeline = _build_pipeline(experiment, config)
        pipeline.fit(
            features[np.asarray(train_indices, dtype=np.int64)],
            dataset.labels[np.asarray(train_indices, dtype=np.int64)],
        )
        probabilities = np.asarray(
            pipeline.predict_proba(features[np.asarray(test_indices, dtype=np.int64)])[:, 1],
            dtype=np.float64,
        )
        evaluations.append(
            FoldEvaluation(
                experiment=experiment,
                feature_mode=feature_mode,
                fold=fold,
                train_indices=train_indices,
                test_indices=test_indices,
                y_true=dataset.labels[np.asarray(test_indices, dtype=np.int64)].copy(),
                probabilities=probabilities,
                threshold=threshold,
                validation_rows=len(train_indices),
            )
        )
    return tuple(evaluations)


def _model_name(experiment: Experiment) -> str:
    if experiment == "E1":
        return E1_MODEL_NAME
    if experiment == "E2":
        return E2_MODEL_NAME
    return E3_MODEL_NAME


def _model_version(experiment: Experiment, artifacts: dict[Experiment, ArtifactRecord]) -> str:
    if experiment == "E1":
        return E1_MODEL_VERSION
    artifact = artifacts.get(experiment)
    if artifact is not None:
        return artifact.model_version
    return E2_MODEL_VERSION if experiment == "E2" else E3_MODEL_VERSION


def _artifact_threshold(
    experiment: Experiment,
    artifacts: dict[Experiment, ArtifactRecord],
) -> float | None:
    if experiment == "E1":
        return None
    artifact = artifacts.get(experiment)
    return artifact.threshold if artifact is not None else None


def _result_row(
    *,
    experiment: Experiment,
    feature_mode: FeatureMode,
    fold: str,
    scope: str,
    model_version: str,
    threshold: float,
    artifact_threshold: float | None,
    metrics: dict[str, float | int],
    config: ComparisonConfig,
    commit_hash: str,
    config_hash: str,
    data_manifest_hash: str,
    library_versions: str,
    train_rows: int | None = None,
    validation_rows: int | None = None,
    test_rows: int | None = None,
    test_auctions: int | None = None,
    positive_rate: float | None = None,
    reproducibility_verified: bool = False,
    shap_compatible: bool | None = None,
) -> dict[str, str]:
    threshold_delta = threshold - artifact_threshold if artifact_threshold is not None else None
    row = {name: "" for name in RESULT_CSV_FIELDNAMES}
    row.update(
        {
            "experiment": experiment,
            "model": _model_name(experiment),
            "modelVersion": model_version,
            "fold": fold,
            "scope": scope,
            "feature_mode": feature_mode,
            "record_type": "metrics",
            "threshold": _format_float(threshold),
            "artifact_threshold": (
                _format_float(artifact_threshold) if artifact_threshold is not None else ""
            ),
            "threshold_delta": (
                _format_float(threshold_delta) if threshold_delta is not None else ""
            ),
            "threshold_selection": THRESHOLD_STRATEGY,
            "seed": _format_int(config.seed),
            "n_splits": _format_int(config.n_splits),
            "inner_n_splits": _format_int(config.inner_n_splits),
            "commit_hash": commit_hash,
            "config_hash": config_hash,
            "data_manifest_hash": data_manifest_hash,
            "library_versions": library_versions,
            "reproducibility_verified": str(reproducibility_verified).lower(),
            "shap_compatible": (
                str(shap_compatible).lower() if shap_compatible is not None else ""
            ),
        }
    )
    if train_rows is not None:
        row["train_rows"] = _format_int(train_rows)
    if validation_rows is not None:
        row["validation_rows"] = _format_int(validation_rows)
    if test_rows is not None:
        row["test_rows"] = _format_int(test_rows)
    if test_auctions is not None:
        row["test_auctions"] = _format_int(test_auctions)
    if positive_rate is not None:
        row["positive_rate"] = _format_float(positive_rate)
    for metric in ("pr_auc", "roc_auc", "precision", "recall", "f1"):
        row[metric] = _format_float(float(metrics[metric]))
    for metric in ("tp", "fp", "tn", "fn"):
        row[metric] = _format_int(int(metrics[metric]))
    return row


def _metric_rows(
    dataset: UciDataset,
    evaluations: Sequence[FoldEvaluation],
    *,
    config: ComparisonConfig,
    commit_hash: str,
    config_hash: str,
    model_version: str,
    artifact_threshold: float | None,
    library_versions: str,
    shap_compatible: bool | None,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    fold_metrics: list[dict[str, float | int]] = []
    for evaluation in evaluations:
        metrics = compute_binary_metrics(
            evaluation.y_true,
            evaluation.probabilities,
            threshold=evaluation.threshold,
        )
        metrics_dict: dict[str, float | int] = {
            "pr_auc": metrics.pr_auc,
            "roc_auc": metrics.roc_auc,
            "precision": metrics.precision,
            "recall": metrics.recall,
            "f1": metrics.f1,
            "tp": metrics.tp,
            "fp": metrics.fp,
            "tn": metrics.tn,
            "fn": metrics.fn,
        }
        fold_metrics.append(metrics_dict)
        test_indices = np.asarray(evaluation.test_indices, dtype=np.int64)
        rows.append(
            _result_row(
                experiment=evaluation.experiment,
                feature_mode=evaluation.feature_mode,
                fold=f"fold_{evaluation.fold}",
                scope="fold",
                model_version=model_version,
                threshold=evaluation.threshold,
                artifact_threshold=artifact_threshold,
                metrics=metrics_dict,
                config=config,
                commit_hash=commit_hash,
                config_hash=config_hash,
                data_manifest_hash=dataset.dataset_sha256,
                library_versions=library_versions,
                train_rows=len(evaluation.train_indices),
                validation_rows=evaluation.validation_rows,
                test_rows=len(evaluation.test_indices),
                test_auctions=len({dataset.auction_ids[index] for index in test_indices}),
                positive_rate=float(np.mean(evaluation.y_true)),
                shap_compatible=shap_compatible,
            )
        )

    pooled_y = np.concatenate([evaluation.y_true for evaluation in evaluations])
    pooled_probabilities = np.concatenate([evaluation.probabilities for evaluation in evaluations])
    pooled_thresholds = np.concatenate(
        [
            np.full(len(evaluation.y_true), evaluation.threshold, dtype=np.float64)
            for evaluation in evaluations
        ]
    )
    pooled_metrics = _pooled_metrics(pooled_y, pooled_probabilities, pooled_thresholds)
    mean_threshold = statistics.fmean(evaluation.threshold for evaluation in evaluations)
    rows.append(
        _result_row(
            experiment=evaluations[0].experiment,
            feature_mode=evaluations[0].feature_mode,
            fold="pooled",
            scope="pooled",
            model_version=model_version,
            threshold=mean_threshold,
            artifact_threshold=artifact_threshold,
            metrics=pooled_metrics,
            config=config,
            commit_hash=commit_hash,
            config_hash=config_hash,
            data_manifest_hash=dataset.dataset_sha256,
            library_versions=library_versions,
            train_rows=len(dataset.labels),
            validation_rows=len(dataset.labels),
            test_rows=len(pooled_y),
            test_auctions=len(set(dataset.auction_ids)),
            positive_rate=float(np.mean(pooled_y)),
            shap_compatible=shap_compatible,
        )
    )

    mean_metrics = {
        metric: statistics.fmean(float(item[metric]) for item in fold_metrics)
        for metric in ("pr_auc", "roc_auc", "precision", "recall", "f1")
    }
    mean_metrics.update({metric: 0 for metric in ("tp", "fp", "tn", "fn")})
    rows.append(
        _result_row(
            experiment=evaluations[0].experiment,
            feature_mode=evaluations[0].feature_mode,
            fold="fold_mean",
            scope="fold_mean",
            model_version=model_version,
            threshold=mean_threshold,
            artifact_threshold=artifact_threshold,
            metrics=mean_metrics,
            config=config,
            commit_hash=commit_hash,
            config_hash=config_hash,
            data_manifest_hash=dataset.dataset_sha256,
            library_versions=library_versions,
            shap_compatible=shap_compatible,
        )
    )

    std_metrics = {
        metric: statistics.stdev(float(item[metric]) for item in fold_metrics)
        for metric in ("pr_auc", "roc_auc", "precision", "recall", "f1")
    }
    std_metrics.update({metric: 0 for metric in ("tp", "fp", "tn", "fn")})
    rows.append(
        _result_row(
            experiment=evaluations[0].experiment,
            feature_mode=evaluations[0].feature_mode,
            fold="fold_std",
            scope="fold_std",
            model_version=model_version,
            threshold=statistics.stdev(evaluation.threshold for evaluation in evaluations),
            artifact_threshold=artifact_threshold,
            metrics=std_metrics,
            config=config,
            commit_hash=commit_hash,
            config_hash=config_hash,
            data_manifest_hash=dataset.dataset_sha256,
            library_versions=library_versions,
            shap_compatible=shap_compatible,
        )
    )
    return rows


def _pairwise_rows(
    evaluations: dict[tuple[Experiment, FeatureMode], tuple[FoldEvaluation, ...]],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    pairs = (("E1", "E2"), ("E1", "E3"), ("E2", "E3"))
    for feature_mode in ("full", "runtime"):
        for metric in ("pr_auc", "f1"):
            for model_a, model_b in pairs:
                a_eval = evaluations[(cast(Experiment, model_a), feature_mode)]
                b_eval = evaluations[(cast(Experiment, model_b), feature_mode)]
                a_values = [
                    float(
                        getattr(
                            compute_binary_metrics(
                                item.y_true,
                                item.probabilities,
                                threshold=item.threshold,
                            ),
                            metric,
                        )
                    )
                    for item in a_eval
                ]
                b_values = [
                    float(
                        getattr(
                            compute_binary_metrics(
                                item.y_true,
                                item.probabilities,
                                threshold=item.threshold,
                            ),
                            metric,
                        )
                    )
                    for item in b_eval
                ]
                differences = [a - b for a, b in zip(a_values, b_values, strict=True)]
                mean_difference = statistics.fmean(differences)
                fold_std = statistics.stdev(differences)
                if mean_difference > fold_std:
                    conclusion = f"{model_a} better"
                elif mean_difference < -fold_std:
                    conclusion = f"{model_b} better"
                else:
                    conclusion = "not distinguishable"
                rows.append(
                    {
                        "feature_mode": feature_mode,
                        "metric": metric,
                        "model_a": model_a,
                        "model_b": model_b,
                        "mean_difference": _format_float(mean_difference),
                        "fold_std": _format_float(fold_std),
                        "conclusion": conclusion,
                    }
                )
    return rows


def _extract_shap_contributions(
    raw_values: object,
    expected_value: object,
) -> tuple[NDArray[np.float64], float]:
    if isinstance(raw_values, list):
        values = np.asarray(raw_values)
        if values.ndim == 3 and values.shape[0] == 2:
            contributions = values[1, 0, :]
        else:
            contributions = values[0]
    else:
        values = np.asarray(raw_values)
        if values.ndim == 3:
            if values.shape[0] == 2 and values.shape[1] == 1:
                contributions = values[1, 0, :]
            elif values.shape[2] > 1:
                contributions = values[0, :, 1]
            else:
                contributions = values[0, :, 0]
        elif values.ndim == 2:
            contributions = values[0]
        elif values.ndim == 1:
            contributions = values
        else:
            raise ValueError("Unexpected SHAP value dimensions")

    expected_array = np.asarray(expected_value)
    if expected_array.ndim == 0:
        expected = float(expected_array)
    elif expected_array.size > 1:
        expected = float(expected_array.reshape(-1)[1])
    else:
        expected = float(expected_array.reshape(-1)[0])
    return np.asarray(contributions, dtype=np.float64), expected


def _rank_positive_contributions(
    contributions: NDArray[np.float64],
) -> tuple[tuple[str, ...], tuple[float, ...]]:
    ranked = sorted(
        (
            (float(value), FEATURE_NAMES[index])
            for index, value in enumerate(contributions)
            if math.isfinite(float(value)) and float(value) > 0.0
        ),
        key=lambda item: item[0],
        reverse=True,
    )[:3]
    return (
        tuple(name for _, name in ranked),
        tuple(value for value, _ in ranked),
    )


def explain_shap(
    pipeline: Pipeline,
    feature_vector: NDArray[np.float64],
) -> tuple[tuple[str, ...], tuple[float, ...], tuple[str, ...], float, float]:
    import shap as shap_module

    model = pipeline.named_steps["model"]
    transformed = pipeline[:-1].transform(feature_vector.reshape(1, -1))
    explainer = shap_module.TreeExplainer(model)
    raw_values = explainer.shap_values(transformed)
    contributions, expected = _extract_shap_contributions(
        raw_values,
        explainer.expected_value,
    )
    probability = float(model.predict_proba(transformed)[0, 1])
    model_output = (
        float(model.predict(transformed, raw_score=True)[0])
        if isinstance(model, lightgbm.LGBMClassifier)
        else probability
    )
    additivity_error = abs(model_output - (expected + float(np.sum(contributions))))
    features, values = _rank_positive_contributions(contributions)
    reasons = tuple(SHAP_REASON_BY_FEATURE[name] for name in features)
    return features, values, reasons, additivity_error, probability


def _select_shap_samples(
    dataset: UciDataset,
    evaluations: Sequence[FoldEvaluation],
    *,
    seed: int,
) -> list[tuple[int, int, str]]:
    candidates: dict[str, list[tuple[int, int, str]]] = {key: [] for key in SHAP_SAMPLE_COUNTS}
    for evaluation in evaluations:
        for row_index, test_index in enumerate(evaluation.test_indices):
            y_true = int(evaluation.y_true[row_index])
            predicted = int(evaluation.probabilities[row_index] >= evaluation.threshold)
            category = (
                "tp"
                if y_true == 1 and predicted == 1
                else "fp"
                if y_true == 0 and predicted == 1
                else "fn"
                if y_true == 1 and predicted == 0
                else "tn"
            )
            candidates[category].append(
                (test_index, evaluation.fold, dataset.record_ids[test_index])
            )
    rng = random.Random(seed)
    selected: list[tuple[int, int, str]] = []
    for category, count in SHAP_SAMPLE_COUNTS.items():
        rng.shuffle(candidates[category])
        selected.extend(candidates[category][:count])
    return selected


def _shap_row(
    *,
    experiment: Experiment,
    artifact: ArtifactRecord,
    dataset: UciDataset,
    sample: tuple[int, int, str],
    evaluation: FoldEvaluation,
    commit_hash: str,
    seed: int,
) -> dict[str, str]:
    test_index, fold, sample_key = sample
    feature_vector = dataset.features[test_index]
    if artifact.shap_compatible:
        first = explain_shap(artifact.pipeline, feature_vector)
        second = explain_shap(artifact.pipeline, feature_vector)
        features, values, reasons, additivity_error, probability = first
        stable = (
            features == second[0]
            and np.allclose(values, second[1], rtol=1e-10, atol=1e-12)
            and reasons == second[2]
        )
        reason_mode = "shap"
    else:
        features = ()
        values = ()
        reasons = ()
        additivity_error = 0.0
        probability = float(artifact.pipeline.predict_proba(feature_vector.reshape(1, -1))[0, 1])
        stable = False
        reason_mode = "rules"

    row_index = evaluation.test_indices.index(test_index)
    y_true = int(evaluation.y_true[row_index])
    fold_prediction = int(evaluation.probabilities[row_index] >= evaluation.threshold)
    reason_mapping_valid = all(reason in set(SHAP_REASON_BY_FEATURE.values()) for reason in reasons)
    id_columns_present = any(name in UCI_ID_COLUMNS for name in features)
    return {
        "experiment": experiment,
        "model": _model_name(experiment),
        "modelVersion": artifact.model_version,
        "sample_key": sample_key,
        "record_id": dataset.record_ids[test_index],
        "auction_id": dataset.auction_ids[test_index],
        "bidder_id": dataset.bidder_ids[test_index],
        "fold": str(fold),
        "y_true": str(y_true),
        "fold_prediction": str(fold_prediction),
        "fold_threshold": _format_float(evaluation.threshold),
        "probability": _format_float(probability),
        "top_features": json.dumps(features),
        "shap_values": json.dumps(values),
        "reason_codes": json.dumps(reasons),
        "positive_contribution_count": str(len(features)),
        "additivity_error": _format_float(additivity_error),
        "additivity_ok": str(additivity_error <= 1e-5).lower(),
        "shap_stable": str(stable).lower(),
        "reason_mapping_valid": str(reason_mapping_valid).lower(),
        "id_columns_present": str(id_columns_present).lower(),
        "reason_mode": reason_mode,
        "seed": str(seed),
        "commit_hash": commit_hash,
        "data_manifest_hash": dataset.dataset_sha256,
    }


def _threshold_e4_rows(
    *,
    evaluations: dict[tuple[Experiment, FeatureMode], tuple[FoldEvaluation, ...]],
    artifacts: dict[Experiment, ArtifactRecord],
    config: ComparisonConfig,
    commit_hash: str,
    config_hash: str,
    data_manifest_hash: str,
    library_versions: str,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for feature_mode in ("full", "runtime"):
        for experiment in ("E2", "E3"):
            artifact = artifacts[cast(Experiment, experiment)]
            for evaluation in evaluations[(cast(Experiment, experiment), feature_mode)]:
                row = {name: "" for name in RESULT_CSV_FIELDNAMES}
                row.update(
                    {
                        "experiment": "E4",
                        "model": _model_name(cast(Experiment, experiment)),
                        "modelVersion": artifact.model_version,
                        "fold": f"fold_{evaluation.fold}",
                        "scope": "threshold_comparison",
                        "feature_mode": feature_mode,
                        "record_type": "threshold_comparison",
                        "threshold": _format_float(evaluation.threshold),
                        "artifact_threshold": _format_float(artifact.threshold),
                        "threshold_delta": _format_float(evaluation.threshold - artifact.threshold),
                        "threshold_selection": THRESHOLD_STRATEGY,
                        "seed": str(config.seed),
                        "n_splits": str(config.n_splits),
                        "inner_n_splits": str(config.inner_n_splits),
                        "commit_hash": commit_hash,
                        "config_hash": config_hash,
                        "data_manifest_hash": data_manifest_hash,
                        "library_versions": library_versions,
                        "shap_compatible": str(artifact.shap_compatible).lower(),
                    }
                )
                rows.append(row)
    return rows


def _current_library_versions() -> dict[str, str]:
    return _library_versions()


def _validate_artifact(
    experiment: Experiment,
    artifact_path: Path,
    metadata_path: Path,
    *,
    sample_features: NDArray[np.float64],
) -> ArtifactRecord:
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ValueError(f"Artifact metadata must be an object: {metadata_path}")
    pipeline = cast(Pipeline, joblib.load(artifact_path))
    issues: list[str] = []
    feature_names = metadata.get("feature_names")
    if feature_names != list(FEATURE_NAMES):
        raise ValueError(f"{artifact_path.name} feature_names do not match app/fraud/features.py")
    model_version = metadata.get("modelVersion")
    if not isinstance(model_version, str) or model_version != artifact_path.stem:
        raise ValueError(f"{artifact_path.name} modelVersion mismatch")
    threshold = metadata.get("threshold")
    if not isinstance(threshold, int | float) or not math.isfinite(float(threshold)):
        raise ValueError(f"{artifact_path.name} has invalid threshold")
    runtime_compatible = metadata.get("runtime_compatible")
    shap_compatible = metadata.get("shap_compatible")
    if not isinstance(runtime_compatible, bool):
        raise ValueError(f"{artifact_path.name} has invalid runtime_compatible")
    if not isinstance(shap_compatible, bool):
        raise ValueError(f"{artifact_path.name} has invalid shap_compatible")

    metadata_versions = metadata.get("library_versions")
    if isinstance(metadata_versions, dict):
        current_versions = _current_library_versions()
        for name, version in current_versions.items():
            if str(metadata_versions.get(name)) != version:
                issues.append(f"library_version_mismatch:{name}")
    else:
        issues.append("missing_library_versions")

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
    clean_probabilities = np.asarray(json.loads(completed.stdout), dtype=np.float64)
    current_probabilities = np.asarray(
        pipeline.predict_proba(sample_features)[:, 1],
        dtype=np.float64,
    )
    if not np.allclose(current_probabilities, clean_probabilities, rtol=1e-8, atol=1e-10):
        issues.append("clean_process_reload_mismatch")

    return ArtifactRecord(
        experiment=experiment,
        model_version=model_version,
        threshold=float(threshold),
        shap_compatible=shap_compatible,
        runtime_compatible=runtime_compatible,
        pipeline=pipeline,
        issues=tuple(issues),
    )


def load_artifacts(models_dir: Path) -> dict[Experiment, ArtifactRecord]:
    artifacts: dict[Experiment, ArtifactRecord] = {}
    sample_features = np.zeros((3, len(FEATURE_NAMES)), dtype=np.float64)
    for experiment, prefix in (("E2", "rf-"), ("E3", "lgbm-")):
        paths = sorted(models_dir.glob(f"{prefix}*.joblib"))
        if len(paths) != 1:
            raise ValueError(
                f"Expected exactly one {prefix} artifact in {models_dir}, found {len(paths)}"
            )
        artifact_path = paths[0]
        metadata_path = artifact_path.with_suffix(".metadata.json")
        if not metadata_path.is_file():
            raise FileNotFoundError(f"Missing metadata sidecar: {metadata_path}")
        artifacts[cast(Experiment, experiment)] = _validate_artifact(
            cast(Experiment, experiment),
            artifact_path,
            metadata_path,
            sample_features=sample_features,
        )
    return artifacts


def _e4_shap_rows(
    *,
    dataset: UciDataset,
    evaluations: dict[tuple[Experiment, FeatureMode], tuple[FoldEvaluation, ...]],
    artifacts: dict[Experiment, ArtifactRecord],
    seed: int,
    commit_hash: str,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for experiment in ("E2", "E3"):
        experiment_typed = cast(Experiment, experiment)
        artifact = artifacts[experiment_typed]
        full_evaluations = evaluations[(experiment_typed, "full")]
        samples = _select_shap_samples(dataset, full_evaluations, seed=seed)
        for sample in samples:
            evaluation = next(item for item in full_evaluations if item.fold == sample[1])
            rows.append(
                _shap_row(
                    experiment=experiment_typed,
                    artifact=artifact,
                    dataset=dataset,
                    sample=sample,
                    evaluation=evaluation,
                    commit_hash=commit_hash,
                    seed=seed,
                )
            )
    return rows


def _e4_result_rows(
    shap_rows: Sequence[dict[str, str]],
    *,
    config: ComparisonConfig,
    config_hash: str,
    data_manifest_hash: str,
    library_versions: str,
    commit_hash: str,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for shap_row in shap_rows:
        row = {name: "" for name in RESULT_CSV_FIELDNAMES}
        row.update(
            {
                "experiment": "E4",
                "model": shap_row["model"],
                "modelVersion": shap_row["modelVersion"],
                "fold": shap_row["fold"],
                "scope": "shap_evidence",
                "feature_mode": "full",
                "record_type": "shap_evidence",
                "seed": str(config.seed),
                "n_splits": str(config.n_splits),
                "inner_n_splits": str(config.inner_n_splits),
                "commit_hash": commit_hash,
                "config_hash": config_hash,
                "data_manifest_hash": data_manifest_hash,
                "library_versions": library_versions,
                "shap_compatible": str(shap_row["reason_mode"] == "shap").lower(),
                "shap_stable": shap_row["shap_stable"],
                "additivity_ok": shap_row["additivity_ok"],
                "reason_mapping_valid": shap_row["reason_mapping_valid"],
                "id_columns_present": shap_row["id_columns_present"],
                "positive_contribution_count": shap_row["positive_contribution_count"],
                "sample_key": shap_row["sample_key"],
                "record_id": shap_row["record_id"],
                "auction_id": shap_row["auction_id"],
                "bidder_id": shap_row["bidder_id"],
                "y_true": shap_row["y_true"],
                "probability": shap_row["probability"],
                "top_features": shap_row["top_features"],
                "shap_values": shap_row["shap_values"],
                "reason_codes": shap_row["reason_codes"],
                "reason_mode": shap_row["reason_mode"],
            }
        )
        rows.append(row)
    return rows


def run_comparison(
    csv_path: Path,
    *,
    config: ComparisonConfig | None = None,
    models_dir: Path | None = None,
    e1_predictions: Path | None = None,
    git_commit: str | None = None,
) -> ComparisonPayload:
    resolved_config = config if config is not None else ComparisonConfig()
    config = resolved_config
    if not csv_path.is_file():
        raise FileNotFoundError(f"UCI CSV not found: {csv_path}")
    dataset = load_uci_dataset(csv_path)
    if dataset.feature_names != FEATURE_NAMES:
        raise ValueError("Loaded feature names do not match app/fraud/features.py")
    for forbidden in (*UCI_ID_COLUMNS, UCI_LABEL_COLUMN):
        if forbidden in dataset.feature_names:
            raise ValueError(f"Forbidden column in X: {forbidden}")

    if e1_predictions is not None:
        splits = build_splits_from_e1_predictions(
            dataset,
            e1_predictions,
            n_splits=config.n_splits,
        )
    else:
        splits = _stable_group_splits(
            dataset.auction_ids,
            [int(value) for value in dataset.labels],
            n_splits=config.n_splits,
        )
    split_fingerprint = compute_split_fingerprint(
        dataset.record_ids,
        dataset.auction_ids,
        splits,
    )
    commit_hash = git_commit if git_commit is not None else _git_commit()
    artifacts = load_artifacts(models_dir) if models_dir is not None else {}
    library_versions = json.dumps(
        _library_versions(),
        sort_keys=True,
        separators=(",", ":"),
    )
    config_payload: dict[str, object] = {
        "seed": config.seed,
        "n_splits": config.n_splits,
        "inner_n_splits": config.inner_n_splits,
        "n_estimators": config.n_estimators,
        "group_key": "Auction_ID",
        "split_strategy": "GroupKFold",
        "outer_split_source": "e1_predictions"
        if e1_predictions is not None
        else "stable_group_kfold",
        "inner_split_strategy": "group_size_desc_auction_id_asc_least_loaded_fold",
        "outer_fold_by_auction": {
            auction_id: split.fold for split in splits for auction_id in split.val_auction_ids
        },
        "threshold_strategy": THRESHOLD_STRATEGY,
        "feature_modes": ["full", "runtime"],
        "feature_names": list(FEATURE_NAMES),
        "excluded_columns": [*UCI_ID_COLUMNS, UCI_LABEL_COLUMN],
        "split_fingerprint_sha256": split_fingerprint,
        "dataset_sha256": dataset.dataset_sha256,
        "commit_hash": commit_hash,
        "library_versions": _library_versions(),
    }
    config_hash = _config_hash(config_payload)
    evaluations: dict[tuple[Experiment, FeatureMode], tuple[FoldEvaluation, ...]] = {}
    result_rows: list[dict[str, str]] = []
    for feature_mode in ("full", "runtime"):
        for experiment in ("E1", "E2", "E3"):
            experiment_typed = cast(Experiment, experiment)
            feature_mode_typed = cast(FeatureMode, feature_mode)
            fold_evaluations = evaluate_model(
                dataset,
                experiment_typed,
                feature_mode_typed,
                splits=splits,
                config=config,
            )
            evaluations[(experiment_typed, feature_mode_typed)] = fold_evaluations
            model_version = _model_version(experiment_typed, artifacts)
            artifact_threshold = _artifact_threshold(experiment_typed, artifacts)
            shap_compatible = (
                artifacts[experiment_typed].shap_compatible
                if experiment_typed in artifacts
                else None
            )
            result_rows.extend(
                _metric_rows(
                    dataset,
                    fold_evaluations,
                    config=config,
                    commit_hash=commit_hash,
                    config_hash=config_hash,
                    model_version=model_version,
                    artifact_threshold=artifact_threshold,
                    library_versions=library_versions,
                    shap_compatible=shap_compatible,
                )
            )

    comparison_rows = _pairwise_rows(evaluations)
    threshold_rows = (
        _threshold_e4_rows(
            evaluations=evaluations,
            artifacts=artifacts,
            config=config,
            commit_hash=commit_hash,
            config_hash=config_hash,
            data_manifest_hash=dataset.dataset_sha256,
            library_versions=library_versions,
        )
        if artifacts
        else []
    )
    shap_rows = (
        _e4_shap_rows(
            dataset=dataset,
            evaluations=evaluations,
            artifacts=artifacts,
            seed=config.seed,
            commit_hash=commit_hash,
        )
        if artifacts
        else []
    )
    e4_rows = threshold_rows + _e4_result_rows(
        shap_rows,
        config=config,
        config_hash=config_hash,
        data_manifest_hash=dataset.dataset_sha256,
        library_versions=library_versions,
        commit_hash=commit_hash,
    )
    all_evaluations = tuple(
        evaluation for key_evaluations in evaluations.values() for evaluation in key_evaluations
    )
    bug_issues = sorted(issue for artifact in artifacts.values() for issue in artifact.issues)
    bug_log = (
        "\n".join(
            [
                "# Bug Log",
                "",
                f"- Commit: `{commit_hash}`",
                *[f"- {issue}" for issue in bug_issues],
                "",
            ]
        )
        if bug_issues
        else ""
    )
    return ComparisonPayload(
        result_rows=result_rows,
        comparison_rows=comparison_rows,
        e4_rows=e4_rows,
        shap_rows=shap_rows,
        config_payload=config_payload,
        fold_evaluations=all_evaluations,
        bug_log=bug_log,
    )


def _render_csv(
    fieldnames: Sequence[str],
    rows: Sequence[dict[str, str]],
) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=fieldnames,
        extrasaction="ignore",
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def render_outputs(payload: ComparisonPayload) -> dict[str, bytes]:
    result_rows_by_experiment = {
        experiment: [row for row in payload.result_rows if row["experiment"] == experiment]
        for experiment in ("E1", "E2", "E3")
    }
    outputs = {
        "fraud_e1.csv": _render_csv(
            RESULT_CSV_FIELDNAMES,
            result_rows_by_experiment["E1"],
        ),
        "fraud_e2.csv": _render_csv(
            RESULT_CSV_FIELDNAMES,
            result_rows_by_experiment["E2"],
        ),
        "fraud_e3.csv": _render_csv(
            RESULT_CSV_FIELDNAMES,
            result_rows_by_experiment["E3"],
        ),
        "fraud_e4.csv": _render_csv(RESULT_CSV_FIELDNAMES, payload.e4_rows),
        "fraud_e1_e2_e3_comparison.csv": _render_csv(
            COMPARISON_CSV_FIELDNAMES,
            payload.comparison_rows,
        ),
        "fraud_e4_shap.csv": _render_csv(
            SHAP_CSV_FIELDNAMES,
            payload.shap_rows,
        ),
        "fraud_compare_config.json": (
            json.dumps(payload.config_payload, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8"),
    }
    if payload.bug_log:
        outputs["Bug_Log.md"] = payload.bug_log.encode("utf-8")
    return outputs


def _validate_output_directory(out_dir: Path) -> None:
    # F13/F16 own these file names in the shared results directory.
    # Refuse to overwrite a CSV with a different schema.
    expected_headers = {
        "fraud_e1.csv": RESULT_CSV_FIELDNAMES,
        "fraud_e2.csv": RESULT_CSV_FIELDNAMES,
        "fraud_e3.csv": RESULT_CSV_FIELDNAMES,
        "fraud_e1_e2_e3_comparison.csv": COMPARISON_CSV_FIELDNAMES,
    }
    for name, expected in expected_headers.items():
        path = out_dir / name
        if not path.is_file():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            header = tuple(next(csv.reader(handle), ()))
        if header != expected:
            raise ValueError(
                f"Refusing to overwrite incompatible results file {path}. "
                "Use a separate output directory such as results/tf03."
            )


def _write_outputs(out_dir: Path, outputs: dict[str, bytes]) -> None:
    _validate_output_directory(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, content in outputs.items():
        (out_dir / name).write_bytes(content)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument(
        "--e1-predictions",
        type=Path,
        help="Reuse the existing F13 outer GroupKFold assignments.",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--n-splits", type=int, default=DEFAULT_N_SPLITS)
    parser.add_argument("--inner-n-splits", type=int, default=DEFAULT_INNER_N_SPLITS)
    parser.add_argument("--n-estimators", type=int, default=DEFAULT_N_ESTIMATORS)
    parser.add_argument("--repeat", type=int, choices=(1, 2), default=1)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    _validate_output_directory(args.out)
    config = ComparisonConfig(
        seed=args.seed,
        n_splits=args.n_splits,
        inner_n_splits=args.inner_n_splits,
        n_estimators=args.n_estimators,
    )
    first = run_comparison(
        args.data,
        config=config,
        models_dir=args.models_dir,
        e1_predictions=args.e1_predictions,
    )
    outputs = render_outputs(first)
    if args.repeat == 2:
        second = run_comparison(
            args.data,
            config=config,
            models_dir=args.models_dir,
            e1_predictions=args.e1_predictions,
        )
        second_outputs = render_outputs(second)
        if outputs != second_outputs:
            raise RuntimeError("Two runs with the same seed produced different outputs")
        for row in first.result_rows + first.e4_rows:
            row["reproducibility_verified"] = "true"
        outputs = render_outputs(first)
    _write_outputs(args.out, outputs)


if __name__ == "__main__":
    main()
