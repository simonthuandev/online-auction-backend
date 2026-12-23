from __future__ import annotations

import csv
import random
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from app.fraud.compare import (
    ComparisonConfig,
    _rank_positive_contributions,
    _write_outputs,
    evaluate_model,
    explain_shap,
    run_comparison,
)
from app.fraud.eda import EXPECTED_UCI_COLUMNS
from app.fraud.features import FEATURE_NAMES, UCI_ID_COLUMNS
from app.fraud.train import (
    TreeTrainConfig,
    build_group_splits,
    build_tree_pipeline,
    load_uci_dataset,
)


def _write_synthetic_uci_csv(path: Path, *, seed: int = 7) -> Path:
    rng = random.Random(seed)
    rows: list[list[str]] = []
    record_index = 1
    for auction_index in range(12):
        for row_index in range(6):
            is_shill = (auction_index + row_index) % 4 == 0
            if is_shill:
                values = [
                    0.75 + rng.uniform(0.0, 0.2),
                    0.55 + rng.uniform(0.0, 0.35),
                    1.0 if row_index % 2 == 0 else 0.5,
                    0.85 + rng.uniform(0.0, 0.14),
                    0.50 + rng.uniform(0.0, 0.2),
                    0.80 + rng.uniform(0.0, 0.15),
                    0.10 + rng.uniform(0.0, 0.2),
                    0.05 + rng.uniform(0.0, 0.1),
                    7.0,
                ]
            else:
                values = [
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
                    f"rec-{record_index:05d}",
                    f"auc-{auction_index:03d}",
                    f"bidder-{auction_index}-{row_index}",
                    *(f"{value:.6f}" for value in values),
                    "1" if is_shill else "0",
                ]
            )
            record_index += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(list(EXPECTED_UCI_COLUMNS))
        writer.writerows(rows)
    return path


def _config() -> ComparisonConfig:
    return ComparisonConfig(
        seed=7,
        n_splits=3,
        inner_n_splits=2,
        n_estimators=10,
    )


def test_fixture_comparison_has_shared_folds_and_reproducible_outputs(
    tmp_path: Path,
) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv")
    config = _config()
    first = run_comparison(csv_path, config=config, git_commit="fixed-sha")
    second = run_comparison(csv_path, config=config, git_commit="fixed-sha")

    assert first.result_rows == second.result_rows
    assert first.comparison_rows == second.comparison_rows
    assert first.config_payload == second.config_payload
    assert len(first.fold_evaluations) == len(second.fold_evaluations)
    for left, right in zip(
        first.fold_evaluations,
        second.fold_evaluations,
        strict=True,
    ):
        assert left.experiment == right.experiment
        assert left.feature_mode == right.feature_mode
        assert left.fold == right.fold
        assert left.train_indices == right.train_indices
        assert left.test_indices == right.test_indices
        assert np.array_equal(left.y_true, right.y_true)
        assert np.array_equal(left.probabilities, right.probabilities)
        assert left.threshold == right.threshold

    dataset = load_uci_dataset(csv_path)
    assert dataset.feature_names == FEATURE_NAMES
    assert all(id_column not in dataset.feature_names for id_column in UCI_ID_COLUMNS)
    for experiment in ("E1", "E2", "E3"):
        full = [
            item
            for item in first.fold_evaluations
            if item.experiment == experiment and item.feature_mode == "full"
        ]
        runtime = [
            item
            for item in first.fold_evaluations
            if item.experiment == experiment and item.feature_mode == "runtime"
        ]
        assert [item.train_indices for item in full] == [item.train_indices for item in runtime]
        assert [item.test_indices for item in full] == [item.test_indices for item in runtime]
        for evaluation in full:
            train_groups = {dataset.auction_ids[index] for index in evaluation.train_indices}
            test_groups = {dataset.auction_ids[index] for index in evaluation.test_indices}
            assert train_groups.isdisjoint(test_groups)


def test_threshold_uses_validation_only_when_test_labels_change(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv")
    dataset = load_uci_dataset(csv_path)
    splits = build_group_splits(
        dataset.auction_ids,
        [int(value) for value in dataset.labels],
        n_splits=3,
    )
    config = _config()
    original = evaluate_model(
        dataset,
        "E1",
        "full",
        splits=splits,
        config=config,
    )

    changed_labels = dataset.labels.copy()
    changed_labels[np.asarray(splits[0].val_indices)] = (
        1 - changed_labels[np.asarray(splits[0].val_indices)]
    )
    changed = replace(dataset, labels=changed_labels)
    changed_evaluation = evaluate_model(
        changed,
        "E1",
        "full",
        splits=splits,
        config=config,
    )

    assert original[0].threshold == changed_evaluation[0].threshold


def test_shap_additivity_stability_and_top_three_rule(tmp_path: Path) -> None:
    csv_path = _write_synthetic_uci_csv(tmp_path / "uci.csv")
    dataset = load_uci_dataset(csv_path)
    pipeline = build_tree_pipeline(
        config=TreeTrainConfig(
            experiment="E2",
            seed=7,
            n_splits=3,
            n_estimators=10,
        )
    )
    pipeline.fit(dataset.features, dataset.labels)
    first = explain_shap(pipeline, dataset.features[0])
    second = explain_shap(pipeline, dataset.features[0])

    assert len(first[0]) <= 3
    assert all(name not in UCI_ID_COLUMNS for name in first[0])
    assert first[3] <= 1e-5
    assert first[0] == second[0]
    assert np.allclose(first[1], second[1], rtol=1e-10, atol=1e-12)
    assert first[2] == second[2]

    features, values = _rank_positive_contributions(
        np.asarray([0.1, 0.0, -0.2, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0])
    )
    assert features == ("bidder_tendency", "last_bidding")
    assert values == (0.1, 0.05)


def test_missing_uci_csv_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="UCI CSV not found"):
        run_comparison(tmp_path / "missing.csv", config=_config())



def test_comparison_cannot_overwrite_legacy_training_results(tmp_path: Path) -> None:
    metrics_path = tmp_path / "fraud_e1.csv"
    legacy_bytes = b"experiment_id,scope,pr_auc\nE1,oof_overall,0.9\n"
    metrics_path.write_bytes(legacy_bytes)
    with pytest.raises(ValueError, match="Refusing to overwrite incompatible results"):
        _write_outputs(tmp_path, {"fraud_e1.csv": b"new results"})
    assert metrics_path.read_bytes() == legacy_bytes
