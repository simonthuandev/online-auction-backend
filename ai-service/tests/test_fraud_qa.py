from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
import pytest
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

from app.fraud.features import (
    FEATURE_NAMES,
    FeatureSupportCounts,
    FeatureVectorResult,
    normalize_feature_map,
)
from app.fraud.realtime import (
    DEFAULT_RULE_CONFIG,
    RuleConfig,
    evaluate_rules,
)

AI_SERVICE_DIR = Path(__file__).resolve().parents[1]
MODELS_DIR = AI_SERVICE_DIR / "models"


def _feature_result(
    *,
    tendency: float,
    bidding_ratio: float,
    winning_ratio: float,
) -> FeatureVectorResult:
    return FeatureVectorResult(
        features={
            "bidder_tendency": tendency,
            "bidding_ratio": bidding_ratio,
            "successive_outbidding": None,
            "last_bidding": 0.5,
            "auction_bids": 1.0,
            "auction_starting_price": 100000.0,
            "early_bidding": 1.0,
            "winning_ratio": winning_ratio,
            "auction_duration": 3600.0,
        },
        missing_features=("successive_outbidding",),
        insufficient_data_reasons={},
        support=FeatureSupportCounts(
            bidder_history_auctions=10,
            bidder_seller_auctions=10,
            bidder_won_auctions=0,
            prefix_total_bids=6,
            prefix_bidder_bids=3,
            category_peer_auctions=1,
        ),
        stage="realtime",
        as_of=datetime(2026, 2, 1, 10, 0, tzinfo=UTC),
        excluded_future_bids=0,
        excluded_future_history_auctions=0,
    )


def test_rule_boundaries_are_exact_and_just_outside() -> None:
    exact = evaluate_rules(
        _feature_result(
            tendency=0.80,
            bidding_ratio=0.50,
            winning_ratio=0.10,
        )
    )
    assert exact.score == pytest.approx(1.0)
    assert exact.flagged is True
    assert exact.reasons == (
        "high_seller_concentration",
        "high_bidding_ratio",
        "low_winning_ratio",
    )

    just_outside = evaluate_rules(
        _feature_result(
            tendency=0.799999,
            bidding_ratio=0.499999,
            winning_ratio=0.100001,
        )
    )
    assert just_outside.score == 0.0
    assert just_outside.flagged is False
    assert just_outside.reasons == ()

    two_signals = evaluate_rules(
        _feature_result(
            tendency=0.80,
            bidding_ratio=0.50,
            winning_ratio=1.0,
        )
    )
    assert two_signals.score == pytest.approx(2 / 3)
    assert two_signals.flagged is True

    custom_threshold = RuleConfig(
        threshold=0.666668,
        tendency_weight=DEFAULT_RULE_CONFIG.tendency_weight,
        bidding_ratio_weight=DEFAULT_RULE_CONFIG.bidding_ratio_weight,
        winning_ratio_weight=DEFAULT_RULE_CONFIG.winning_ratio_weight,
    )
    below_custom_threshold = evaluate_rules(
        _feature_result(
            tendency=0.80,
            bidding_ratio=0.50,
            winning_ratio=1.0,
        ),
        custom_threshold,
    )
    assert below_custom_threshold.score == pytest.approx(2 / 3)
    assert below_custom_threshold.flagged is False


def test_rule_threshold_mutation_changes_the_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feature_result = _feature_result(
        tendency=0.80,
        bidding_ratio=0.499999,
        winning_ratio=1.0,
    )
    baseline = evaluate_rules(feature_result)
    assert baseline.score == pytest.approx(1 / 3)
    assert baseline.reasons == ("high_seller_concentration",)

    monkeypatch.setattr(
        "app.fraud.realtime.TENDENCY_RULE_THRESHOLD",
        0.81,
    )
    mutated = evaluate_rules(feature_result)
    assert mutated.score == 0.0
    assert mutated.flagged is False
    assert mutated.reasons == ()


def test_normalizer_handles_extreme_values_nan_and_input_mutation() -> None:
    raw: dict[str, object] = {
        "bidder_tendency": 1e308,
        "bidding_ratio": -1e308,
        "successive_outbidding": float("nan"),
        "last_bidding": float("inf"),
        "auction_bids": -1.0,
        "auction_starting_price": 1e308,
        "early_bidding": 2.0,
        "winning_ratio": -1.0,
        "auction_duration": 1e308,
    }
    before = raw.copy()

    normalized, reasons = normalize_feature_map(raw, source="realtime")

    assert raw == before
    assert normalized["bidder_tendency"] == 1.0
    assert normalized["bidding_ratio"] == 0.0
    assert normalized["successive_outbidding"] is None
    assert reasons["successive_outbidding"] == "non_finite_value"
    assert normalized["last_bidding"] is None
    assert reasons["last_bidding"] == "non_finite_value"
    assert normalized["auction_bids"] == 0.0
    assert normalized["auction_starting_price"] == 1e308
    assert normalized["early_bidding"] == 1.0
    assert normalized["winning_ratio"] == 0.0
    assert normalized["auction_duration"] == 1e308


@pytest.mark.parametrize(
    ("artifact_name", "expected_sha256", "expected_size"),
    [
        (
            "rf-3e24ffb-f23a8d4e33c2.joblib",
            "5A8A0C18F6B2A52A44FB5A862C2A6C2D66A3CF59FE9FF1439ACFA9ECDF57AE37",
            1_019_489,
        ),
        (
            "lgbm-3e24ffb-fa619d1d6b9f.joblib",
            "F36238E8570934E39AC338C0663136EBD897BC39DD305A916B29532A107E465D",
            415_149,
        ),
    ],
)
def test_documented_artifact_integrity(
    artifact_name: str,
    expected_sha256: str,
    expected_size: int,
) -> None:
    artifact_path = MODELS_DIR / artifact_name
    assert artifact_path.stat().st_size == expected_size
    assert hashlib.sha256(artifact_path.read_bytes()).hexdigest().upper() == expected_sha256


def test_compatible_artifact_loads_in_clean_process(tmp_path: Path) -> None:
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

    model_path = tmp_path / "clean_process.joblib"
    card_path = tmp_path / "clean_process_card.json"
    joblib.dump(pipeline, model_path)
    card_path.write_text(
        json.dumps(
            {
                "modelVersion": "clean-process-v1",
                "featureNames": list(FEATURE_NAMES),
                "threshold": 0.5,
                "handlesMissingValues": True,
                "supportedStages": ["realtime"],
                "runtimeCompatibility": {"compatibleForRuntime": True},
            }
        ),
        encoding="utf-8",
    )

    code = (
        "import sys;"
        "from pathlib import Path;"
        "from app.fraud.realtime import load_compatible_artifact;"
        "artifact = load_compatible_artifact(Path(sys.argv[1]), Path(sys.argv[2]));"
        "assert artifact is not None;"
        "assert artifact.model_version == 'clean-process-v1';"
        "print('clean-process-load-ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(model_path), str(card_path)],
        cwd=AI_SERVICE_DIR,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "clean-process-load-ok"
