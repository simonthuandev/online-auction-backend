"""Train, calibrate, threshold-tune, and export the runtime ML fraud model."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import lightgbm as lgb
import numpy as np
import sklearn
from lightgbm import LGBMClassifier
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from app.fraud.features import (
    ML_FEATURE_NAMES,
    ML_FEATURE_SCHEMA,
    to_ml_ordered_vector,
)
from app.fraud.realtime import evaluate_rules
from app.simulate.fraud_ml import SimulatedMLRow, generate_ml_runtime_dataset


@dataclass(frozen=True)
class EvalMetrics:
    precision: float
    recall: float
    f1: float
    pr_auc: float
    fpr: float
    brier: float
    tp: int
    fp: int
    tn: int
    fn: int


def _git_commit() -> str:
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _compute_metrics(
    y_true: np.ndarray[Any, Any],
    y_prob: np.ndarray[Any, Any],
    threshold: float,
) -> EvalMetrics:
    y_pred = (y_prob >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel()
    fpr = float(fp / (fp + tn)) if (fp + tn) > 0 else 0.0
    pr_auc = float(average_precision_score(y_true, y_prob)) if len(np.unique(y_true)) > 1 else 0.0
    return EvalMetrics(
        precision=float(precision_score(y_true, y_pred, zero_division=0)),
        recall=float(recall_score(y_true, y_pred, zero_division=0)),
        f1=float(f1_score(y_true, y_pred, zero_division=0)),
        pr_auc=pr_auc,
        fpr=fpr,
        brier=float(brier_score_loss(y_true, y_prob)),
        tp=int(tp),
        fp=int(fp),
        tn=int(tn),
        fn=int(fn),
    )


def _select_threshold_on_val(
    y_val: np.ndarray[Any, Any],
    val_prob: np.ndarray[Any, Any],
    *,
    target_precision: float = 0.85,
) -> float:
    precisions, recalls, thresholds = precision_recall_curve(y_val, val_prob)
    best_thresh = 0.5
    best_f1 = -1.0
    for p, r, t in zip(precisions[:-1], recalls[:-1], thresholds, strict=True):
        if p >= target_precision and (p + r) > 0:
            f1 = 2 * p * r / (p + r)
            if f1 > best_f1:
                best_f1 = f1
                best_thresh = float(t)
    if best_f1 < 0:
        for p, r, t in zip(precisions[:-1], recalls[:-1], thresholds, strict=True):
            if (p + r) > 0:
                f1 = 2 * p * r / (p + r)
                if f1 > best_f1:
                    best_f1 = f1
                    best_thresh = float(t)
    return round(min(max(best_thresh, 0.05), 0.95), 6)


def _hypothetical_precision(tpr: float, fpr: float, prevalence: float) -> float:
    denom = prevalence * tpr + (1.0 - prevalence) * fpr
    if denom <= 0.0:
        return 0.0
    return float((prevalence * tpr) / denom)


def _rows_to_xy(rows: list[SimulatedMLRow]) -> tuple[np.ndarray[Any, Any], np.ndarray[Any, Any]]:
    x = np.asarray([to_ml_ordered_vector(r.ml_features) for r in rows], dtype=np.float64)
    y = np.asarray([r.is_shill for r in rows], dtype=np.int64)
    return x, y


def _dataset_hash(rows: list[SimulatedMLRow]) -> str:
    h = hashlib.sha256()
    for r in rows:
        vec = to_ml_ordered_vector(r.ml_features)
        line = f"{r.auction_id}|{r.bidder_id}|{r.is_shill}|" + ",".join(f"{v:.6f}" for v in vec)
        h.update(line.encode("utf-8"))
    return h.hexdigest()


def run_training(
    *,
    seed: int = 42,
    models_dir: Path = Path("ai-service/models"),
    results_dir: Path = Path("results"),
) -> dict[str, Any]:
    rows, sim_summary = generate_ml_runtime_dataset(seed=seed)
    by_split: dict[str, list[SimulatedMLRow]] = {
        "train": [],
        "val": [],
        "test_seen": [],
        "test_unseen": [],
    }
    for r in rows:
        if r.split in by_split:
            by_split[r.split].append(r)

    # Assert strict auction_id group isolation across splits
    split_auctions = {k: {r.auction_id for r in v} for k, v in by_split.items()}
    for a, b in [
        ("train", "val"),
        ("train", "test_seen"),
        ("train", "test_unseen"),
        ("val", "test_seen"),
    ]:
        overlap = split_auctions[a] & split_auctions[b]
        if overlap:
            raise RuntimeError(f"Group leakage between {a} and {b}: {len(overlap)} auctions")

    x_train, y_train = _rows_to_xy(by_split["train"])
    x_val, y_val = _rows_to_xy(by_split["val"])
    x_test_seen, y_test_seen = _rows_to_xy(by_split["test_seen"])
    x_test_unseen, y_test_unseen = _rows_to_xy(by_split["test_unseen"])
    all_test_rows = by_split["test_seen"] + by_split["test_unseen"]
    x_test_all = np.vstack([x_test_seen, x_test_unseen])
    y_test_all = np.concatenate([y_test_seen, y_test_unseen])

    candidates: dict[str, tuple[Any, bool]] = {
        "logistic_regression": (
            Pipeline(
                [
                    ("scaler", StandardScaler()),
                    (
                        "clf",
                        LogisticRegression(
                            class_weight="balanced",
                            max_iter=1000,
                            random_state=seed,
                        ),
                    ),
                ]
            ),
            False,
        ),
        "random_forest": (
            RandomForestClassifier(
                n_estimators=200,
                max_depth=8,
                min_samples_leaf=3,
                class_weight="balanced",
                random_state=seed,
                n_jobs=-1,
            ),
            True,
        ),
        "lightgbm": (
            LGBMClassifier(
                n_estimators=200,
                learning_rate=0.05,
                num_leaves=31,
                min_child_samples=10,
                class_weight="balanced",
                random_state=seed,
                verbose=-1,
                n_jobs=1,
            ),
            True,
        ),
    }

    commit_hash = _git_commit()
    results_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)

    summary_rows: list[dict[str, Any]] = []
    scenario_rows: list[dict[str, Any]] = []
    baserate_rows: list[dict[str, Any]] = []

    trained_info: dict[str, dict[str, Any]] = {}

    # Evaluate rules-v1 baseline on test_seen, test_unseen, test_all
    for split_name, split_rows in [
        ("test_seen", by_split["test_seen"]),
        ("test_unseen", by_split["test_unseen"]),
        ("test_all", all_test_rows),
    ]:
        y_true = np.asarray([r.is_shill for r in split_rows], dtype=np.int64)
        y_prob = np.asarray(
            [evaluate_rules(r.rules_features_result).score for r in split_rows],
            dtype=np.float64,
        )
        m = _compute_metrics(y_true, y_prob, threshold=2 / 3)
        summary_rows.append(
            {
                "model": "rules-v1",
                "split": split_name,
                "threshold": round(2 / 3, 6),
                "precision": round(m.precision, 6),
                "recall": round(m.recall, 6),
                "f1": round(m.f1, 6),
                "pr_auc": round(m.pr_auc, 6),
                "fpr": round(m.fpr, 6),
                "brier": round(m.brier, 6),
                "tp": m.tp,
                "fp": m.fp,
                "tn": m.tn,
                "fn": m.fn,
                "seed": seed,
                "commit": commit_hash,
            }
        )
        if split_name == "test_all":
            for prev in (0.01, 0.02, 0.05):
                baserate_rows.append(
                    {
                        "model": "rules-v1",
                        "prevalence": prev,
                        "tpr": round(m.recall, 6),
                        "fpr": round(m.fpr, 6),
                        "expected_precision": round(
                            _hypothetical_precision(m.recall, m.fpr, prev), 6
                        ),
                    }
                )
            for scen in sorted({r.scenario for r in split_rows}):
                s_idx = [i for i, r in enumerate(split_rows) if r.scenario == scen]
                s_true = y_true[s_idx]
                s_pred = (y_prob[s_idx] >= (2 / 3)).astype(int)
                flagged_rate = float(np.mean(s_pred))
                scenario_rows.append(
                    {
                        "model": "rules-v1",
                        "scenario": scen,
                        "count": len(s_idx),
                        "is_shill": int(s_true[0]),
                        "flagged_count": int(np.sum(s_pred)),
                        "flagged_rate": round(flagged_rate, 6),
                    }
                )

    for name, (estimator, shap_ok) in candidates.items():
        estimator.fit(x_train, y_train)
        val_prob_raw = estimator.predict_proba(x_val)[:, 1]
        # Check calibration with CalibratedClassifierCV (cv=3 on train).
        calibrator = CalibratedClassifierCV(estimator, method="sigmoid", cv=3)
        calibrator.fit(x_train, y_train)
        val_prob_cal = calibrator.predict_proba(x_val)[:, 1]

        brier_raw = float(brier_score_loss(y_val, val_prob_raw))
        brier_cal = float(brier_score_loss(y_val, val_prob_cal))
        # Keep raw tree estimator for SHAP compatibility when Brier is close.
        use_calibrated = brier_cal < brier_raw and not shap_ok
        chosen_est = calibrator if use_calibrated else estimator
        val_prob = val_prob_cal if use_calibrated else val_prob_raw

        threshold = _select_threshold_on_val(y_val, val_prob, target_precision=0.85)
        val_metrics = _compute_metrics(y_val, val_prob, threshold)

        trained_info[name] = {
            "estimator": chosen_est,
            "threshold": threshold,
            "val_metrics": val_metrics,
            "shap_compatible": shap_ok and not use_calibrated,
            "calibrated": use_calibrated,
        }

        for split_name, x_s, y_s, split_rows in [
            ("val", x_val, y_val, by_split["val"]),
            ("test_seen", x_test_seen, y_test_seen, by_split["test_seen"]),
            ("test_unseen", x_test_unseen, y_test_unseen, by_split["test_unseen"]),
            ("test_all", x_test_all, y_test_all, all_test_rows),
        ]:
            probs = chosen_est.predict_proba(x_s)[:, 1]
            m = _compute_metrics(y_s, probs, threshold)
            summary_rows.append(
                {
                    "model": name,
                    "split": split_name,
                    "threshold": threshold,
                    "precision": round(m.precision, 6),
                    "recall": round(m.recall, 6),
                    "f1": round(m.f1, 6),
                    "pr_auc": round(m.pr_auc, 6),
                    "fpr": round(m.fpr, 6),
                    "brier": round(m.brier, 6),
                    "tp": m.tp,
                    "fp": m.fp,
                    "tn": m.tn,
                    "fn": m.fn,
                    "seed": seed,
                    "commit": commit_hash,
                }
            )
            if split_name == "test_all":
                for prev in (0.01, 0.02, 0.05):
                    baserate_rows.append(
                        {
                            "model": name,
                            "prevalence": prev,
                            "tpr": round(m.recall, 6),
                            "fpr": round(m.fpr, 6),
                            "expected_precision": round(
                                _hypothetical_precision(m.recall, m.fpr, prev), 6
                            ),
                        }
                    )
                for scen in sorted({r.scenario for r in split_rows}):
                    s_idx = [i for i, r in enumerate(split_rows) if r.scenario == scen]
                    s_true = y_s[s_idx]
                    s_pred = (probs[s_idx] >= threshold).astype(int)
                    scenario_rows.append(
                        {
                            "model": name,
                            "scenario": scen,
                            "count": len(s_idx),
                            "is_shill": int(s_true[0]),
                            "flagged_count": int(np.sum(s_pred)),
                            "flagged_rate": round(float(np.mean(s_pred)), 6),
                        }
                    )

    # Write CSV reports
    def _write_csv(path: Path, data: list[dict[str, Any]]) -> None:
        if not data:
            return
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(data[0].keys()))
            writer.writeheader()
            writer.writerows(data)

    _write_csv(results_dir / "fraud_ml_runtime_summary.csv", summary_rows)
    _write_csv(results_dir / "fraud_ml_runtime_scenarios.csv", scenario_rows)
    _write_csv(results_dir / "fraud_ml_runtime_baserates.csv", baserate_rows)

    # Select best model on validation F1 (tie-break PR-AUC)
    best_name = max(
        trained_info.keys(),
        key=lambda k: (trained_info[k]["val_metrics"].f1, trained_info[k]["val_metrics"].pr_auc),
    )
    best = trained_info[best_name]
    data_hash = _dataset_hash(by_split["train"])
    model_id = f"{best_name}-runtime-v2-{commit_hash}-s{seed}"
    model_path = models_dir / f"{model_id}.joblib"
    card_path = models_dir / f"{model_id}.model_card.json"

    joblib.dump(best["estimator"], model_path)
    card_payload = {
        "model_id": model_id,
        "model_version": model_id,
        "model_family": best_name,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "git_commit": commit_hash,
        "seed": seed,
        "training_data_hash": data_hash,
        "feature_schema": ML_FEATURE_SCHEMA,
        "feature_names": list(ML_FEATURE_NAMES),
        "threshold": best["threshold"],
        "handles_missing_values": False,
        "shap_compatible": best["shap_compatible"],
        "supported_stages": ["realtime", "post_auction"],
        "runtime_compatible": False,
        "validation_metrics": {
            "precision": round(best["val_metrics"].precision, 6),
            "recall": round(best["val_metrics"].recall, 6),
            "f1": round(best["val_metrics"].f1, 6),
            "pr_auc": round(best["val_metrics"].pr_auc, 6),
            "fpr": round(best["val_metrics"].fpr, 6),
        },
        "library_versions": {
            "scikit_learn": sklearn.__version__,
            "lightgbm": lgb.__version__,
            "joblib": joblib.__version__,
            "numpy": np.__version__,
        },
        "simulation_summary": sim_summary,
    }
    card_path.write_text(json.dumps(card_payload, indent=2), encoding="utf-8")

    return {
        "best_model": best_name,
        "model_id": model_id,
        "model_path": str(model_path),
        "card_path": str(card_path),
        "threshold": best["threshold"],
        "summary_rows": summary_rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--models-dir", type=Path, default=Path("ai-service/models"))
    parser.add_argument("--results-dir", type=Path, default=Path("results"))
    args = parser.parse_args()
    out = run_training(seed=args.seed, models_dir=args.models_dir, results_dir=args.results_dir)
    print(json.dumps({k: v for k, v in out.items() if k != "summary_rows"}, indent=2))


if __name__ == "__main__":
    main()
