"""Verify feature alignment & runtime compatibility before enabling runtime_compatible=true."""

from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import joblib
import numpy as np

from app.fraud.features import (
    ML_FEATURE_NAMES,
    ML_FEATURE_UNITS,
    ML_SCHEMA_VERSION,
    AuctionMetadata,
    BidRecord,
    HistoricalAuctionRecord,
    extract_ml_runtime_features,
    to_ml_ordered_vector,
)
from app.fraud.realtime import load_compatible_artifact_with_reason


def run_feature_alignment_checks() -> list[tuple[str, list[float]]]:
    """Run >= 5 hand-verified feature extraction cases."""
    t0 = datetime(2026, 3, 1, 10, 0, 0, tzinfo=UTC)
    cases: list[tuple[str, list[float]]] = []

    # Case 1: Classic solo shill (5/5 history with same seller, 0 wins, 3/4 bids, early bid at 10%, last at 80%, 4h)
    hist_1 = [
        HistoricalAuctionRecord(
            auction_id=f"h1-{i}",
            seller_id="seller-1",
            category_id="cat-1",
            start_time=t0 - timedelta(days=10 - i),
            ended_at=t0 - timedelta(days=10 - i) + timedelta(hours=2),
            winner_id="other",
            bidder_participated=True,
        )
        for i in range(5)
    ]
    peers_1 = [
        HistoricalAuctionRecord(
            auction_id=f"p1-{i}",
            seller_id="seller-x",
            category_id="cat-1",
            start_time=t0 - timedelta(days=5 + i),
            ended_at=t0 - timedelta(days=5 + i) + timedelta(hours=4),
            winner_id="other",
            bidder_participated=False,
            bid_times=(
                t0 - timedelta(days=5 + i) + timedelta(hours=1),
                t0 - timedelta(days=5 + i) + timedelta(hours=2),
            ),
        )
        for i in range(2)
    ]
    res1 = extract_ml_runtime_features(
        auction=AuctionMetadata(
            auction_id="a1",
            seller_id="seller-1",
            category_id="cat-1",
            starting_price_vnd="500000",
            start_time=t0,
            end_time=t0 + timedelta(hours=4),
        ),
        bidder_id="b1",
        stage="post_auction",
        as_of=t0 + timedelta(hours=4),
        bids=[
            BidRecord("e1", "b1", t0 + timedelta(minutes=24)),   # 10%
            BidRecord("e2", "b2", t0 + timedelta(minutes=96)),   # 40%
            BidRecord("e3", "b1", t0 + timedelta(minutes=144)),  # 60%
            BidRecord("e4", "b1", t0 + timedelta(minutes=192)),  # 80%
        ],
        bidder_history=hist_1,
        category_peer_auctions=peers_1,
    )
    vec1 = to_ml_ordered_vector(res1.features)
    assert math.isclose(vec1[0], 1.0, abs_tol=1e-6)
    assert math.isclose(vec1[1], 0.75, abs_tol=1e-6)
    assert math.isclose(vec1[2], 0.80, abs_tol=1e-6)
    assert math.isclose(vec1[3], 2.0, abs_tol=1e-6)  # 4 / 2.0
    assert math.isclose(vec1[4], math.log1p(500000.0), abs_tol=1e-6)
    assert math.isclose(vec1[5], 0.10, abs_tol=1e-6)
    assert math.isclose(vec1[6], 0.0, abs_tol=1e-6)
    assert math.isclose(vec1[7], 4.0, abs_tol=1e-6)
    cases.append(("case_1_solo_shill", vec1))

    # Case 2: Newcomer with no history and no category peers -> fallback auction_bids=1.0
    res2 = extract_ml_runtime_features(
        auction=AuctionMetadata(
            auction_id="a2",
            seller_id="seller-2",
            category_id="cat-2",
            starting_price_vnd="1000000",
            start_time=t0,
            end_time=t0 + timedelta(hours=2),
        ),
        bidder_id="newcomer",
        stage="post_auction",
        as_of=t0 + timedelta(hours=2),
        bids=[
            BidRecord("e1", "other", t0 + timedelta(minutes=30)),
            BidRecord("e2", "newcomer", t0 + timedelta(minutes=90)),  # 75%
        ],
        bidder_history=[],
        category_peer_auctions=[],
    )
    vec2 = to_ml_ordered_vector(res2.features)
    assert math.isclose(vec2[0], 0.0, abs_tol=1e-6)
    assert math.isclose(vec2[1], 0.5, abs_tol=1e-6)
    assert math.isclose(vec2[2], 0.75, abs_tol=1e-6)
    assert math.isclose(vec2[3], 1.0, abs_tol=1e-6)
    assert math.isclose(vec2[4], math.log1p(1000000.0), abs_tol=1e-6)
    assert math.isclose(vec2[5], 0.75, abs_tol=1e-6)
    assert math.isclose(vec2[6], 0.0, abs_tol=1e-6)
    assert math.isclose(vec2[7], 2.0, abs_tol=1e-6)
    cases.append(("case_2_newcomer", vec2))

    # Case 3: Loyal frequent winner (4/5 same seller, 3/5 won, late sniper bid at 90%)
    hist_3 = [
        HistoricalAuctionRecord(
            auction_id=f"h3-{i}",
            seller_id="seller-niche" if i < 4 else "seller-other",
            category_id="cat-1",
            start_time=t0 - timedelta(days=10 - i),
            ended_at=t0 - timedelta(days=10 - i) + timedelta(hours=1),
            winner_id="loyal" if i < 3 else "other",
            bidder_participated=True,
        )
        for i in range(5)
    ]
    res3 = extract_ml_runtime_features(
        auction=AuctionMetadata(
            auction_id="a3",
            seller_id="seller-niche",
            category_id="cat-1",
            starting_price_vnd="200000",
            start_time=t0,
            end_time=t0 + timedelta(hours=10),
        ),
        bidder_id="loyal",
        stage="post_auction",
        as_of=t0 + timedelta(hours=10),
        bids=[
            BidRecord("e1", "other", t0 + timedelta(hours=1)),
            BidRecord("e2", "other2", t0 + timedelta(hours=5)),
            BidRecord("e3", "loyal", t0 + timedelta(hours=9)),  # 90%
        ],
        bidder_history=hist_3,
        category_peer_auctions=[],
    )
    vec3 = to_ml_ordered_vector(res3.features)
    assert math.isclose(vec3[0], 0.8, abs_tol=1e-6)
    assert math.isclose(vec3[1], 1 / 3, abs_tol=1e-6)
    assert math.isclose(vec3[2], 0.9, abs_tol=1e-6)
    assert math.isclose(vec3[5], 0.9, abs_tol=1e-6)
    assert math.isclose(vec3[6], 0.6, abs_tol=1e-6)
    assert math.isclose(vec3[7], 10.0, abs_tol=1e-6)
    cases.append(("case_3_loyal_winner", vec3))

    # Case 4: Mid-auction realtime cutoff excludes future bids
    res4 = extract_ml_runtime_features(
        auction=AuctionMetadata(
            auction_id="a4",
            seller_id="seller-4",
            category_id="cat-1",
            starting_price_vnd="300000",
            start_time=t0,
            end_time=t0 + timedelta(hours=4),
        ),
        bidder_id="b4",
        stage="realtime",
        as_of=t0 + timedelta(hours=2),
        bids=[
            BidRecord("e1", "b4", t0 + timedelta(hours=1)),      # 25%
            BidRecord("e2", "other", t0 + timedelta(hours=2)),   # 50%
            BidRecord("e3", "b4", t0 + timedelta(hours=3)),      # excluded future!
        ],
        bidder_history=[],
        category_peer_auctions=[],
    )
    vec4 = to_ml_ordered_vector(res4.features)
    assert math.isclose(vec4[1], 0.5, abs_tol=1e-6)
    assert math.isclose(vec4[2], 0.25, abs_tol=1e-6)
    assert math.isclose(vec4[5], 0.25, abs_tol=1e-6)
    assert res4.excluded_future_bids == 1
    cases.append(("case_4_realtime_prefix", vec4))

    # Case 5: Zero/missing fields remain non-null finite floats
    res5 = extract_ml_runtime_features(
        auction=AuctionMetadata(
            auction_id="a5",
            seller_id=None,
            category_id=None,
            starting_price_vnd=None,
            start_time=None,
            end_time=None,
        ),
        bidder_id="b5",
        stage="post_auction",
        as_of=t0,
        bids=[],
        bidder_history=[],
        category_peer_auctions=[],
    )
    vec5 = to_ml_ordered_vector(res5.features)
    assert all(math.isfinite(v) for v in vec5)
    assert vec5 == [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0]
    cases.append(("case_5_missing_safe", vec5))

    return cases


def verify_and_activate(model_path: Path, card_path: Path) -> None:
    cases = run_feature_alignment_checks()
    card = json.loads(card_path.read_text(encoding="utf-8"))

    schema = card.get("feature_schema")
    assert isinstance(schema, dict), "Missing feature_schema"
    assert schema.get("schema_version") == ML_SCHEMA_VERSION, "schema_version mismatch"
    expected_features = [{"name": n, "unit": ML_FEATURE_UNITS[n]} for n in ML_FEATURE_NAMES]
    assert schema.get("features") == expected_features, "feature_schema features mismatch"
    assert card.get("feature_names") == list(ML_FEATURE_NAMES), "feature_names mismatch"

    estimator = joblib.load(model_path)
    x = np.asarray([vec for _, vec in cases], dtype=np.float64)
    probs = estimator.predict_proba(x)[:, 1]
    assert len(probs) == len(cases)
    assert all(math.isfinite(float(p)) and 0.0 <= float(p) <= 1.0 for p in probs)

    card["runtime_compatible"] = True
    card_path.write_text(json.dumps(card, indent=2), encoding="utf-8")

    loaded, reason = load_compatible_artifact_with_reason(model_path, card_path)
    assert loaded is not None and reason is None, f"Reload failed: {reason}"
    assert loaded.schema_version == ML_SCHEMA_VERSION
    print(f"VERIFIED_AND_ACTIVATED: {loaded.model_version} (cases={len(cases)}, probs={[round(float(p), 4) for p in probs]})")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-path", type=Path, required=True)
    parser.add_argument("--card-path", type=Path, required=True)
    args = parser.parse_args()
    verify_and_activate(args.model_path, args.card_path)


if __name__ == "__main__":
    main()
