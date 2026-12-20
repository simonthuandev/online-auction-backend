from __future__ import annotations

import csv
import json
import random
from pathlib import Path
from typing import cast

import pytest
from sklearn.linear_model import LogisticRegression

from app.fraud.eda import EXPECTED_UCI_COLUMNS, compute_sha256
from app.fraud.features import FEATURE_NAMES, RUNTIME_UCI_COMPATIBILITY, UCI_ID_COLUMNS
from app.fraud.train import (
    METRICS_CSV_FIELDNAMES,
    PREDICTIONS_CSV_FIELDNAMES,
    TrainConfig,
    TreeExperiment,
    TreeTrainConfig,
    build_group_splits,
    build_lr_pipeline,
    evaluate_e1_baseline,
    evaluate_tree_experiment,
    export_tree_artifact,
    load_uci_dataset,
    run_e1_baseline,
)


def _write_synthetic_uci_csv(
    path: Path,
    *,
    num_auctions: int = 12,
    rows_per_auction: int = 6,
    id_prefix: str = "orig",
    seed: int = 7,
) -> Path:
    rng = random.Random(seed)
    rows: list[list[str]] = []
    rec_seq = 1
    for auc_idx in range(num_auctions):
        auction_id = f"auc-{auc_idx:03d}"
        for row_idx in range(rows_per_auction):
            is_shill = row_idx == 0 and (auc_idx % 2 == 0 or row_idx == 1)
            if auc_idx % 2 == 1 and row_idx == 0:
                is_shill = True
            label = 1 if is_shill else 0
            bidder_id = f"{id_prefix}-bidder-{auc_idx}-{row_idx}"
            if label == 1:
                vals = [
                    0.75 + rng.uniform(0.0, 0.2),
                    0.50 + rng.uniform(0.0, 0.4),
                    1.0 if row_idx % 2 == 0 else 0.5,
                    0.85 + rng.uniform(0.0, 0.14),
                    0.45 + rng.uniform(0.0, 0.2),
                    0.80 + rng.uniform(0.0, 0.15),
                    0.10 + rng.uniform(0.0, 0.2),
                    0.05 + rng.uniform(0.0, 0.1),
                    7.0,
                ]
            else:
                vals = [
                    0.05 + rng.uniform(0.0, 0.2),
                    0.05 + rng.uniform(0.0, 0.15),
                    0.0,
                    0.20 + rng.uniform(0.0, 0.4),
                    0.10 + rng.uniform(0.0, 0.2),
                    0.10 + rng.uniform(0.0, 0.4),
                    0.40 + rng.uniform(0.0, 0.4),
                    0.40 + rng.uniform(0.0, 0.5),
                    3.0,
                ]
            rows.append(
                [
                    f"{id_prefix}-rec-{rec_seq:05d}",
                    auction_id,
                    bidder_id,
                    *(f"{v:.6f}" for v in vals),
                    str(label),
                ]
            )
            rec_seq += 1

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(EXPECTED_UCI_COLUMNS))
        writer.writerows(rows)
    return path


def test_group_kfold_has_no_auction_id_overlap_and_full_oof_coverage(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv", num_auctions=10, rows_per_auction=5)
    dataset = load_uci_dataset(csv_path)
    splits = build_group_splits(
        dataset.auction_ids,
        [int(v) for v in dataset.labels],
        n_splits=5,
    )

    assert len(splits) == 5
    seen_val_indices: list[int] = []
    seen_val_auctions: set[str] = set()
    for split in splits:
        train_auctions = {dataset.auction_ids[i] for i in split.train_indices}
        val_auctions = {dataset.auction_ids[i] for i in split.val_indices}
        assert train_auctions.isdisjoint(val_auctions)
        assert val_auctions == set(split.val_auction_ids)
        seen_val_indices.extend(split.val_indices)
        assert seen_val_auctions.isdisjoint(val_auctions)
        seen_val_auctions.update(val_auctions)

    assert sorted(seen_val_indices) == list(range(len(dataset.labels)))
    assert seen_val_auctions == set(dataset.auction_ids)


def test_id_columns_are_excluded_and_do_not_affect_predictions(tmp_path: Path) -> None:
    csv_a = _write_synthetic_uci_csv(tmp_path / "a.csv", id_prefix="alpha", seed=17)
    csv_b = _write_synthetic_uci_csv(tmp_path / "b.csv", id_prefix="omega-different", seed=17)

    dataset_a = load_uci_dataset(csv_a)
    dataset_b = load_uci_dataset(csv_b)

    assert dataset_a.feature_names == FEATURE_NAMES
    assert dataset_a.features.shape == (72, 9)
    for id_col in UCI_ID_COLUMNS:
        assert id_col not in dataset_a.feature_names

    result_a = evaluate_e1_baseline(dataset_a, TrainConfig(seed=42, n_splits=5), git_commit="abc")
    result_b = evaluate_e1_baseline(dataset_b, TrainConfig(seed=42, n_splits=5), git_commit="abc")

    probs_a = [row["y_prob"] for row in result_a.prediction_rows]
    probs_b = [row["y_prob"] for row in result_b.prediction_rows]
    assert probs_a == probs_b

    metrics_a = [
        (row["scope"], row["pr_auc"], row["roc_auc"], row["f1"]) for row in result_a.metrics_rows
    ]
    metrics_b = [
        (row["scope"], row["pr_auc"], row["roc_auc"], row["f1"]) for row in result_b.metrics_rows
    ]
    assert metrics_a == metrics_b


def test_class_weight_balanced_and_reproducible_outputs(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv", num_auctions=10, rows_per_auction=6)
    config = TrainConfig(seed=42, n_splits=5)

    pipeline = build_lr_pipeline(config)
    model = cast(LogisticRegression, pipeline.named_steps["model"])
    assert model.class_weight == "balanced"
    assert model.random_state == 42

    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    res1 = run_e1_baseline(
        csv_path,
        out1 / "fraud_e1.csv",
        out1 / "fraud_e1_predictions.csv",
        out1 / "fraud_e1_config.json",
        config=config,
        git_commit="fixed-sha",
    )
    res2 = run_e1_baseline(
        csv_path,
        out2 / "fraud_e1.csv",
        out2 / "fraud_e1_predictions.csv",
        out2 / "fraud_e1_config.json",
        config=config,
        git_commit="fixed-sha",
    )

    assert (out1 / "fraud_e1.csv").read_bytes() == (out2 / "fraud_e1.csv").read_bytes()
    assert (out1 / "fraud_e1_predictions.csv").read_bytes() == (
        out2 / "fraud_e1_predictions.csv"
    ).read_bytes()
    assert (
        res1.config_payload["split_fingerprint_sha256"]
        == res2.config_payload["split_fingerprint_sha256"]
    )
    assert res1.config_payload["hyperparameters"] == {
        "class_weight": "balanced",
        "C": 1.0,
        "solver": "lbfgs",
        "max_iter": 1000,
        "random_state": 42,
        "default_threshold": 0.5,
    }
    assert res1.config_payload["excluded_columns"] == [
        "Record_ID",
        "Auction_ID",
        "Bidder_ID",
        "Class",
    ]


def test_runtime_compatibility_metadata_marks_e1_incompatible_for_direct_runtime() -> None:
    config = TrainConfig(seed=42, n_splits=2)
    assert config.n_splits == 2
    expected_incompatible = {
        name
        for name, spec in RUNTIME_UCI_COMPATIBILITY.items()
        if spec.parity_status != "compatible"
    }
    assert len(expected_incompatible) == 5

    # Verify generated config records the incompatibility explicitly.
    from app.fraud.train import _runtime_compatibility_metadata

    compat = _runtime_compatibility_metadata()
    assert compat["compatible_for_direct_runtime_inference"] is False
    incompatible_features = cast(dict[str, object], compat["incompatible_features"])
    assert set(incompatible_features.keys()) == expected_incompatible


def test_rejects_insufficient_groups_and_single_class_folds(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unique Auction_ID groups"):
        build_group_splits(["a1", "a1", "a2"], [0, 1, 0], n_splits=5)

    with pytest.raises(ValueError, match="missing a binary class"):
        build_group_splits(["a1", "a2", "a3", "a4"], [0, 0, 0, 0], n_splits=2)

    bad_csv = tmp_path / "missing_col.csv"
    bad_csv.write_text("Record_ID,Auction_ID\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid UCI CSV schema"):
        load_uci_dataset(bad_csv)


def test_e2_e3_synthetic_outputs_share_e1_split_fingerprint(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(
        tmp_path / "uci.csv",
        num_auctions=12,
        rows_per_auction=6,
    )
    dataset = load_uci_dataset(csv_path)
    e1 = evaluate_e1_baseline(
        dataset,
        TrainConfig(seed=42, n_splits=5),
        git_commit="fixed-sha",
    )
    e1_config = e1.config_payload
    e1_predictions_path = tmp_path / "fraud_e1_predictions.csv"
    with e1_predictions_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=PREDICTIONS_CSV_FIELDNAMES,
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(e1.prediction_rows)

    for experiment in ("E2", "E3"):
        config = TreeTrainConfig(
            experiment=cast(TreeExperiment, experiment),
            seed=42,
            n_splits=5,
            n_estimators=20,
        )
        result = evaluate_tree_experiment(
            dataset,
            config,
            e1_config=e1_config,
            e1_predictions_path=e1_predictions_path,
            git_commit="fixed-sha",
        )
        assert (
            result.config_payload["split_fingerprint_sha256"]
            == (e1_config["split_fingerprint_sha256"])
        )
        assert len(result.prediction_rows) == len(dataset.labels)
        assert {row["fold"] for row in result.prediction_rows} == {"1", "2", "3", "4", "5"}
        assert (
            result.config_payload["runtime_compatibility"][
                "compatible_for_direct_runtime_inference"
            ]
            is False
        )


def test_e2_synthetic_artifact_reload_metadata_and_runtime_null(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(
        tmp_path / "uci.csv",
        num_auctions=12,
        rows_per_auction=6,
    )
    dataset = load_uci_dataset(csv_path)
    e1 = evaluate_e1_baseline(
        dataset,
        TrainConfig(seed=42, n_splits=5),
        git_commit="fixed-sha",
    )
    config = TreeTrainConfig(
        experiment="E2",
        seed=42,
        n_splits=5,
        n_estimators=20,
    )
    result = evaluate_tree_experiment(
        dataset,
        config,
        e1_config=e1.config_payload,
        git_commit="fixed-sha",
    )
    models_dir = tmp_path / "models"
    artifact_path, metadata_path, card_path = export_tree_artifact(
        result,
        dataset,
        models_dir=models_dir,
    )
    assert artifact_path.is_file()
    assert metadata_path.is_file()
    assert card_path.is_file()
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["modelVersion"] == result.model_version
    assert metadata["runtime_compatible"] is False
    assert metadata["clean_process_reload"] is True
    assert metadata["shap_compatible"] is True
    assert metadata["runtime_simulated_metrics"]["successive_outbidding"] == (
        "set_to_null_then_median_imputed"
    )


def test_tree_rejects_e1_split_fingerprint_mismatch(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv", num_auctions=10)
    dataset = load_uci_dataset(csv_path)
    e1 = evaluate_e1_baseline(
        dataset,
        TrainConfig(seed=42, n_splits=5),
        git_commit="fixed-sha",
    )
    bad_e1_config = dict(e1.config_payload)
    bad_e1_config["split_fingerprint_sha256"] = "different"
    with pytest.raises(ValueError, match="E1 split fingerprint mismatch"):
        evaluate_tree_experiment(
            dataset,
            TreeTrainConfig(experiment="E2", seed=42, n_splits=5, n_estimators=20),
            e1_config=bad_e1_config,
            git_commit="fixed-sha",
        )


def test_real_e1_artifacts_match_uci_dataset_when_present() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    csv_path = repo_root / "data" / "uci_shill_bidding.csv"
    metrics_path = repo_root / "results" / "fraud_e1.csv"
    predictions_path = repo_root / "results" / "fraud_e1_predictions.csv"
    config_path = repo_root / "results" / "fraud_e1_config.json"
    if not csv_path.is_file():
        pytest.skip("Real UCI CSV not present in this checkout")

    expected_sha = compute_sha256(csv_path)
    assert metrics_path.is_file()
    assert predictions_path.is_file()
    assert config_path.is_file()

    with metrics_path.open("r", encoding="utf-8", newline="") as handle:
        metrics_reader = csv.DictReader(handle)
        assert tuple(metrics_reader.fieldnames or ()) == METRICS_CSV_FIELDNAMES
        metrics_rows = list(metrics_reader)

    scopes = [row["scope"] for row in metrics_rows]
    assert scopes == [
        "fold_1",
        "fold_2",
        "fold_3",
        "fold_4",
        "fold_5",
        "oof_overall",
        "fold_mean",
        "fold_std",
    ]
    by_scope = {row["scope"]: row for row in metrics_rows}
    oof_row = by_scope["oof_overall"]
    assert oof_row["class_weight"] == "balanced"
    assert oof_row["dataset_sha256"] == expected_sha
    assert oof_row["val_rows"] == "6321"
    assert oof_row["val_auctions"] == "807"
    assert float(oof_row["pr_auc"]) > 0.5
    assert float(oof_row["roc_auc"]) > 0.8

    with predictions_path.open("r", encoding="utf-8", newline="") as handle:
        pred_reader = csv.DictReader(handle)
        assert tuple(pred_reader.fieldnames or ()) == PREDICTIONS_CSV_FIELDNAMES
        pred_rows = list(pred_reader)

    assert len(pred_rows) == 6321
    assert {row["fold"] for row in pred_rows} == {"1", "2", "3", "4", "5"}
    for row in pred_rows:
        prob = float(row["y_prob"])
        assert 0.0 <= prob <= 1.0
        assert row["y_true"] in {"0", "1"}
        assert row["y_pred_05"] in {"0", "1"}
        assert row["y_pred_tuned"] in {"0", "1"}

    config_payload = json.loads(config_path.read_text(encoding="utf-8"))
    assert config_payload["experiment_id"] == "E1"
    assert config_payload["model"] == "logistic_regression"
    assert config_payload["group_key"] == "Auction_ID"
    assert config_payload["feature_names"] == list(FEATURE_NAMES)
    assert config_payload["excluded_columns"] == ["Record_ID", "Auction_ID", "Bidder_ID", "Class"]
    assert config_payload["dataset"]["dataset_sha256"] == expected_sha
    compat = config_payload["runtime_compatibility"]
    assert compat["compatible_for_direct_runtime_inference"] is False
