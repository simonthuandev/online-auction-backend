from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest

from app.fraud.features import HistoricalAuctionRecord, extract_runtime_features
from app.simulate.fraud import (
    AUCTION_FIELDS,
    BID_FIELDS,
    LABEL_FIELDS,
    FraudSimulationConfig,
    generate_fraud_dataset,
    simulate_fraud_dataset,
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def test_same_seed_reproduces_all_files_byte_for_byte(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    different = tmp_path / "different"

    config = FraudSimulationConfig(seed=91, history_days=12, eval_days=4)
    generate_fraud_dataset(config, first, git_commit="fixed-commit")
    generate_fraud_dataset(config, second, git_commit="fixed-commit")
    generate_fraud_dataset(
        FraudSimulationConfig(seed=92, history_days=12, eval_days=4),
        different,
        git_commit="fixed-commit",
    )

    expected_files = {"auctions.csv", "bids.csv", "labels.csv", "manifest.json"}
    assert {path.name for path in first.iterdir()} == expected_files
    for name in expected_files:
        assert (first / name).read_bytes() == (second / name).read_bytes()
    assert (first / "bids.csv").read_bytes() != (different / "bids.csv").read_bytes()

    with pytest.raises(ValueError, match="directory must be empty"):
        generate_fraud_dataset(config, first, git_commit="fixed-commit")


def test_evaluation_split_contains_all_four_scenarios_and_normal_background() -> None:
    dataset = simulate_fraud_dataset(FraudSimulationConfig(seed=42), git_commit="test-sha")

    eval_labels = [lbl for lbl in dataset.labels if lbl.split == "evaluation"]
    eval_scenarios = {lbl.scenario for lbl in eval_labels}
    assert eval_scenarios == {
        "solo_shill",
        "colluding_pair",
        "adaptive_shill",
        "suspicious_legit",
        "normal_legit",
    }

    shill_by_scenario = {(lbl.scenario, lbl.is_shill) for lbl in eval_labels}
    assert ("solo_shill", 1) in shill_by_scenario
    assert ("colluding_pair", 1) in shill_by_scenario
    assert ("adaptive_shill", 1) in shill_by_scenario
    assert ("suspicious_legit", 0) in shill_by_scenario
    assert ("normal_legit", 0) in shill_by_scenario

    colluding_groups = {
        lbl.collusion_group_id for lbl in eval_labels if lbl.scenario == "colluding_pair"
    }
    assert len(colluding_groups) == 1
    assert None not in colluding_groups


def test_simulated_auctions_and_bids_satisfy_backend_invariants(tmp_path: Path) -> None:
    out_dir = tmp_path / "sim"
    generate_fraud_dataset(FraudSimulationConfig(seed=42), out_dir, git_commit="test-sha")

    auctions_rows = _read_csv(out_dir / "auctions.csv")
    bids_rows = _read_csv(out_dir / "bids.csv")
    labels_rows = _read_csv(out_dir / "labels.csv")

    assert tuple(auctions_rows[0].keys()) == AUCTION_FIELDS
    assert tuple(bids_rows[0].keys()) == BID_FIELDS
    assert tuple(labels_rows[0].keys()) == LABEL_FIELDS

    auctions_by_id = {row["auctionId"]: row for row in auctions_rows}
    history_ended = [row["endedAt"] for row in auctions_rows if row["split"] == "history"]
    eval_starts = [row["startTime"] for row in auctions_rows if row["split"] == "evaluation"]
    assert max(history_ended) < min(eval_starts)

    bids_by_auction: dict[str, list[dict[str, str]]] = defaultdict(list)
    seen_event_ids: set[str] = set()
    for row in bids_rows:
        UUID(row["eventId"])
        UUID(row["auctionId"])
        UUID(row["bidderId"])
        assert row["eventId"] not in seen_event_ids
        seen_event_ids.add(row["eventId"])
        assert row["bidTime"].endswith("Z")
        bids_by_auction[row["auctionId"]].append(row)

    for auction_id, auction in auctions_by_id.items():
        UUID(auction["auctionId"])
        UUID(auction["productId"])
        UUID(auction["sellerId"])
        UUID(auction["categoryId"])
        assert auction["currency"] == "VND"
        assert auction["startTime"] < auction["endTime"] < auction["endedAt"]

        auction_bids = sorted(
            bids_by_auction[auction_id],
            key=lambda item: int(item["eventVersion"]),
        )
        assert auction_bids
        starting_price = int(auction["startingPrice"])
        increment = int(auction["bidIncrement"])
        assert starting_price > 0 and increment > 0

        prev_bidder: str | None = None
        prev_amount = 0
        prev_time = ""
        for expected_version, bid in enumerate(auction_bids, start=1):
            assert int(bid["eventVersion"]) == expected_version
            assert bid["bidderId"] != auction["sellerId"]
            assert bid["bidderId"] != prev_bidder
            assert auction["startTime"] <= bid["bidTime"] < auction["endTime"]
            assert bid["bidTime"] > prev_time

            amount = int(bid["amount"])
            if expected_version == 1:
                assert amount >= starting_price
            else:
                assert amount >= prev_amount + increment
            prev_bidder = bid["bidderId"]
            prev_amount = amount
            prev_time = bid["bidTime"]

        assert auction["winnerId"] == auction_bids[-1]["bidderId"]
        assert auction["finalPrice"] == auction_bids[-1]["amount"]


def test_four_behavioral_scenarios_match_f12_runtime_profiles() -> None:
    dataset = simulate_fraud_dataset(FraudSimulationConfig(seed=42), git_commit="test-sha")
    actors = cast(dict[str, object], dataset.manifest["actors"])
    solo_id = cast(str, actors["soloShill"])
    colluder_a, colluder_b = cast(list[str], actors["colludingPair"])
    adaptive_id = cast(str, actors["adaptiveShill"])
    suspicious_id = cast(str, actors["suspiciousLegit"])

    eval_by_tag = {
        tag: next(
            auc for auc in dataset.auctions if auc.split == "evaluation" and auc.scenario_tag == tag
        )
        for tag in ("solo_shill", "colluding_pair", "adaptive_shill", "suspicious_legit")
    }

    # 1. Solo shill: high seller tendency, high bidding ratio, early bid, near-zero win rate.
    solo_auc = eval_by_tag["solo_shill"]
    solo_res = extract_runtime_features(
        auction=solo_auc.to_auction_metadata(),
        bidder_id=solo_id,
        stage="post_auction",
        as_of=solo_auc.ended_at,
        bids=dataset.bids_for_auction(solo_auc.auction_id),
        bidder_history=dataset.history_for_bidder(solo_id),
        category_peer_auctions=dataset.category_peers(solo_auc.category_id),
    )
    assert solo_res.features["bidder_tendency"] is not None
    assert solo_res.features["bidder_tendency"] >= 0.80
    assert solo_res.features["bidding_ratio"] is not None
    assert solo_res.features["bidding_ratio"] >= 0.50
    assert solo_res.support.prefix_total_bids >= 6
    assert solo_res.features["winning_ratio"] is not None
    assert solo_res.features["winning_ratio"] <= 0.10
    assert solo_res.features["early_bidding"] == pytest.approx(1.0)
    assert solo_res.features["auction_bids"] is not None

    # 2. Colluding pair: direct A -> B alternation in auction, concentrated seller & low win rate.
    col_auc = eval_by_tag["colluding_pair"]
    col_bids = dataset.bids_for_auction(col_auc.auction_id)
    assert any(
        {col_bids[i].bidder_id, col_bids[i + 1].bidder_id} == {colluder_a, colluder_b}
        for i in range(len(col_bids) - 1)
    )
    for colluder_id in (colluder_a, colluder_b):
        col_res = extract_runtime_features(
            auction=col_auc.to_auction_metadata(),
            bidder_id=colluder_id,
            stage="post_auction",
            as_of=col_auc.ended_at,
            bids=col_bids,
            bidder_history=dataset.history_for_bidder(colluder_id),
            category_peer_auctions=dataset.category_peers(col_auc.category_id),
        )
        assert col_res.features["bidder_tendency"] is not None
        assert col_res.features["bidder_tendency"] >= 0.80
        assert col_res.features["winning_ratio"] is not None
        assert col_res.features["winning_ratio"] <= 0.10

    # 3. Adaptive shill: deliberately evades static D01 thresholds (tendency < 0.80, wins > 0.10).
    adaptive_eval_targets = [
        auc
        for auc in dataset.auctions
        if auc.split == "evaluation"
        and auc.scenario_tag == "adaptive_shill"
        and any(b.bidder_id == adaptive_id for b in dataset.bids_for_auction(auc.auction_id))
        and auc.winner_id != adaptive_id
    ]
    assert adaptive_eval_targets
    ada_auc = adaptive_eval_targets[0]
    ada_res = extract_runtime_features(
        auction=ada_auc.to_auction_metadata(),
        bidder_id=adaptive_id,
        stage="post_auction",
        as_of=ada_auc.ended_at,
        bids=dataset.bids_for_auction(ada_auc.auction_id),
        bidder_history=dataset.history_for_bidder(adaptive_id),
        category_peer_auctions=dataset.category_peers(ada_auc.category_id),
    )
    assert ada_res.features["bidder_tendency"] is not None
    assert ada_res.features["bidder_tendency"] < 0.80
    assert ada_res.features["winning_ratio"] is not None
    assert ada_res.features["winning_ratio"] > 0.10
    assert ada_res.features["early_bidding"] == pytest.approx(0.0)

    # 4. Suspicious legit: triggers tendency + bidding_ratio signals, yet wins often & isShill=0.
    sus_auc = eval_by_tag["suspicious_legit"]
    sus_res = extract_runtime_features(
        auction=sus_auc.to_auction_metadata(),
        bidder_id=suspicious_id,
        stage="post_auction",
        as_of=sus_auc.ended_at,
        bids=dataset.bids_for_auction(sus_auc.auction_id),
        bidder_history=dataset.history_for_bidder(suspicious_id),
        category_peer_auctions=dataset.category_peers(sus_auc.category_id),
    )
    assert sus_res.features["bidder_tendency"] is not None
    assert sus_res.features["bidder_tendency"] >= 0.80
    assert sus_res.features["bidding_ratio"] is not None
    assert sus_res.features["bidding_ratio"] >= 0.50
    assert sus_res.features["winning_ratio"] is not None
    assert sus_res.features["winning_ratio"] >= 0.25


def test_anti_future_leakage_and_manifest_provenance(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    dataset = generate_fraud_dataset(FraudSimulationConfig(seed=77), out_dir, git_commit="abc123")
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["synthetic"] is True
    assert manifest["dataOrigin"] == "f14_fraud_simulator"
    assert manifest["seed"] == 77
    assert manifest["gitCommit"] == "abc123"
    assert "uci" in manifest["isolationNote"].lower()

    actors = cast(dict[str, object], dataset.manifest["actors"])
    solo_id = cast(str, actors["soloShill"])
    solo_auc = next(
        auc
        for auc in dataset.auctions
        if auc.split == "evaluation" and auc.scenario_tag == "solo_shill"
    )
    all_bids = dataset.bids_for_auction(solo_auc.auction_id)
    mid_bid = all_bids[2]

    baseline = extract_runtime_features(
        auction=solo_auc.to_auction_metadata(),
        bidder_id=solo_id,
        stage="realtime",
        as_of=mid_bid.bid_time,
        bids=all_bids,
        bidder_history=dataset.history_for_bidder(solo_id),
        category_peer_auctions=dataset.category_peers(solo_auc.category_id),
        cutoff_event_version=mid_bid.event_version,
    )
    assert baseline.excluded_future_bids == len(all_bids) - 3

    future_history = HistoricalAuctionRecord(
        auction_id="99999999-9999-4999-8999-999999999999",
        seller_id=solo_auc.seller_id,
        category_id=solo_auc.category_id,
        start_time=solo_auc.start_time + timedelta(hours=1),
        ended_at=solo_auc.start_time + timedelta(hours=5),
        winner_id=solo_id,
        bidder_participated=True,
        bid_times=(solo_auc.start_time + timedelta(hours=2),),
    )
    with_future = extract_runtime_features(
        auction=solo_auc.to_auction_metadata(),
        bidder_id=solo_id,
        stage="realtime",
        as_of=mid_bid.bid_time,
        bids=all_bids,
        bidder_history=(*dataset.history_for_bidder(solo_id), future_history),
        category_peer_auctions=dataset.category_peers(solo_auc.category_id),
        cutoff_event_version=mid_bid.event_version,
    )
    assert with_future.features == baseline.features
    assert with_future.excluded_future_history_auctions > baseline.excluded_future_history_auctions

    with pytest.raises(ValueError, match="history_days"):
        FraudSimulationConfig(history_days=9)
    with pytest.raises(ValueError, match="eval_days"):
        FraudSimulationConfig(eval_days=2)
    with pytest.raises(ValueError, match="timezone"):
        FraudSimulationConfig(start_at=datetime(2026, 2, 1, 0, 0, 0))
    with pytest.raises(ValueError, match="whole seconds"):
        FraudSimulationConfig(start_at=datetime(2026, 2, 1, 0, 0, 0, 500, tzinfo=UTC))
