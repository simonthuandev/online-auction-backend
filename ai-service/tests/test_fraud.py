from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pytest
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

from app.fraud.features import FEATURE_NAMES, AuctionMetadata, extract_runtime_features
from app.fraud.realtime import (
    RULES_MODEL_VERSION,
    load_compatible_artifact,
    score_features,
)
from app.simulate.fraud import FraudSimulationConfig, simulate_fraud_dataset


def _fixed_seed_evaluation_decisions() -> list[tuple[str, bool, str, tuple[str, ...]]]:
    dataset = simulate_fraud_dataset(FraudSimulationConfig(seed=42))
    auctions = {auction.auction_id: auction for auction in dataset.auctions}
    seen: set[tuple[str, str]] = set()
    decisions: list[tuple[str, bool, str, tuple[str, ...]]] = []

    for label in dataset.labels:
        pair = (label.auction_id, label.bidder_id)
        if label.split != "evaluation" or pair in seen:
            continue
        seen.add(pair)
        auction = auctions[label.auction_id]
        feature_result = extract_runtime_features(
            auction=auction.to_auction_metadata(),
            bidder_id=label.bidder_id,
            stage="post_auction",
            as_of=auction.ended_at,
            bids=dataset.bids_for_auction(auction.auction_id),
            bidder_history=dataset.history_for_bidder(label.bidder_id),
            history_is_complete=True,
            category_peer_auctions=dataset.category_peers(auction.category_id),
        )
        decision = score_features(feature_result)
        decisions.append(
            (
                label.scenario,
                decision.flagged,
                decision.model_version,
                decision.reasons,
            )
        )

    return decisions


def test_fixed_seed_simulator_rules_cover_suspicious_false_positive() -> None:
    decisions = _fixed_seed_evaluation_decisions()
    by_scenario: dict[str, list[tuple[bool, str, tuple[str, ...]]]] = {}
    for scenario, flagged, model_version, reasons in decisions:
        by_scenario.setdefault(scenario, []).append((flagged, model_version, reasons))

    assert by_scenario["solo_shill"]
    assert by_scenario["colluding_pair"]
    assert by_scenario["suspicious_legit"]
    assert by_scenario["adaptive_shill"]
    assert by_scenario["normal_legit"]

    for scenario in ("solo_shill", "colluding_pair"):
        assert all(flagged for flagged, _, _ in by_scenario[scenario])
        assert all(
            model_version == RULES_MODEL_VERSION for _, model_version, _ in by_scenario[scenario]
        )
        assert all(reasons for _, _, reasons in by_scenario[scenario])

    assert all(flagged for flagged, _, _ in by_scenario["suspicious_legit"])
    assert all(
        model_version == RULES_MODEL_VERSION
        for _, model_version, _ in by_scenario["suspicious_legit"]
    )
    assert all(
        reasons == ("high_seller_concentration", "high_bidding_ratio")
        for _, _, reasons in by_scenario["suspicious_legit"]
    )

    assert not any(flagged for flagged, _, _ in by_scenario["adaptive_shill"])
    assert not any(flagged for flagged, _, _ in by_scenario["normal_legit"])


def _lightweight_pipeline() -> Pipeline:
    rng = np.random.default_rng(42)
    features = rng.normal(size=(20, len(FEATURE_NAMES)))
    labels = np.array([0] * 10 + [1] * 10, dtype=np.int64)
    features[10:] += 2.5
    pipeline = Pipeline(
        steps=[
            ("imputer", SimpleImputer(strategy="median")),
            ("model", LogisticRegression(random_state=42)),
        ]
    )
    pipeline.fit(features, labels)
    return pipeline


def _write_card(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_artifact_fallback_and_compatible_model_contract(tmp_path: Path) -> None:
    model_path = tmp_path / "runtime.joblib"
    card_path = tmp_path / "runtime_card.json"
    joblib.dump(_lightweight_pipeline(), model_path)

    assert load_compatible_artifact(None) is None

    _write_card(
        card_path,
        {
            "modelVersion": "runtime-false-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 0.5,
            "runtimeCompatibility": {"compatibleForRuntime": False},
        },
    )
    assert load_compatible_artifact(model_path, card_path) is None

    _write_card(
        card_path,
        {
            "modelVersion": "wrong-order-v1",
            "featureNames": list(reversed(FEATURE_NAMES)),
            "threshold": 0.5,
            "runtimeCompatibility": {"compatibleForRuntime": True},
        },
    )
    assert load_compatible_artifact(model_path, card_path) is None

    _write_card(
        card_path,
        {
            "modelVersion": "compatible-v1",
            "featureNames": list(FEATURE_NAMES),
            "threshold": 0.5,
            "handlesMissingValues": True,
            "supportedStages": ["realtime", "post_auction"],
            "runtimeCompatibility": {"compatibleForRuntime": True},
        },
    )
    artifact = load_compatible_artifact(model_path, card_path)
    assert artifact is not None
    assert artifact.model_version == "compatible-v1"
    assert artifact.threshold == pytest.approx(0.5)

    corrupt_path = tmp_path / "corrupt.joblib"
    corrupt_path.write_bytes(b"not-a-joblib")
    assert load_compatible_artifact(corrupt_path, card_path) is None

    feature_result = extract_runtime_features(
        auction=AuctionMetadata(
            auction_id="20000000-0000-4000-8000-000000000001",
            seller_id="10000000-0000-4000-8000-000000000001",
            category_id="30000000-0000-4000-8000-000000000001",
            starting_price_vnd="100000",
            start_time=datetime(2026, 1, 1, tzinfo=UTC),
            end_time=datetime(2026, 1, 1, 1, tzinfo=UTC),
        ),
        bidder_id="10000000-0000-4000-8000-000000000002",
        stage="post_auction",
        as_of=datetime(2026, 1, 1, 1, tzinfo=UTC),
        bids=(),
        bidder_history=(),
        history_is_complete=True,
    )
    fallback_decision = score_features(feature_result)
    assert fallback_decision.mode == "rules"
    assert fallback_decision.model_version == RULES_MODEL_VERSION

    decision = score_features(feature_result, artifact)
    assert decision.mode == "model"
    assert decision.model_version == "compatible-v1"
    assert decision.threshold == pytest.approx(0.5)
    assert 0.0 <= decision.score <= 1.0
