from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.fraud.features import (
    FEATURE_NAMES,
    RUNTIME_UCI_COMPATIBILITY,
    UCI_ID_COLUMNS,
    UCI_LABEL_COLUMN,
    AuctionMetadata,
    BidRecord,
    HistoricalAuctionRecord,
    extract_runtime_features,
    extract_uci_row,
    normalize_feature_map,
    to_ordered_vector,
)

T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
AUC_ID = "20000000-0000-4000-8000-000000000001"
SELLER_A = "10000000-0000-4000-8000-000000000001"
SELLER_B = "10000000-0000-4000-8000-000000000002"
BIDDER_1 = "10000000-0000-4000-8000-000000000003"
BIDDER_2 = "10000000-0000-4000-8000-000000000004"
CAT_WATCH = "30000000-0000-4000-8000-000000000001"
CAT_OTHER = "30000000-0000-4000-8000-000000000002"


def _base_auction(*, category_id: str | None = CAT_WATCH) -> AuctionMetadata:
    return AuctionMetadata(
        auction_id=AUC_ID,
        seller_id=SELLER_A,
        category_id=category_id,
        starting_price_vnd="500000",
        start_time=T0,
        end_time=T0 + timedelta(seconds=1000),
    )


def _hist(
    idx: int,
    *,
    seller_id: str = SELLER_A,
    winner_id: str | None = None,
    ended_offset_s: int = -100,
    category_id: str = CAT_WATCH,
    bidder_participated: bool = True,
    bid_offsets_s: tuple[int, ...] | None = None,
) -> HistoricalAuctionRecord:
    start = T0 + timedelta(seconds=ended_offset_s - 1000)
    ended = T0 + timedelta(seconds=ended_offset_s)
    bid_times = (
        tuple(start + timedelta(seconds=off) for off in bid_offsets_s)
        if bid_offsets_s is not None
        else None
    )
    return HistoricalAuctionRecord(
        auction_id=f"90000000-0000-4000-8000-{idx:012d}",
        seller_id=seller_id,
        category_id=category_id,
        start_time=start,
        ended_at=ended,
        winner_id=winner_id,
        bidder_participated=bidder_participated,
        bid_times=bid_times,
    )


def test_case1_realtime_hand_calculated_all_9_features() -> None:
    # 10 historical auctions: 8 with SELLER_A, 2 with SELLER_B; bidder won 1.
    history = [
        _hist(i, seller_id=SELLER_A, winner_id=BIDDER_1 if i == 1 else BIDDER_2)
        for i in range(1, 9)
    ] + [_hist(i, seller_id=SELLER_B, winner_id=BIDDER_2) for i in range(9, 11)]

    # 2 category peers ended before T0; elapsed_ratio = 500/1000 = 0.5.
    # Peer 1 has 2 bids <= 50% (at 100, 500); Peer 2 has 4 bids <= 50% (at 50, 100, 200, 400).
    # Mean peer bids at 50% = (2 + 4) / 2 = 3.0.
    peers = [
        _hist(101, category_id=CAT_WATCH, ended_offset_s=-200, bid_offsets_s=(100, 500, 900)),
        _hist(
            102,
            category_id=CAT_WATCH,
            ended_offset_s=-300,
            bid_offsets_s=(50, 100, 200, 400, 800),
        ),
        _hist(103, category_id=CAT_OTHER, ended_offset_s=-300, bid_offsets_s=(10, 20)),
    ]

    # Prefix up to T0+500s has 6 bids: 3 by BIDDER_1 (200s, 350s, 500s) and 3 by BIDDER_2.
    bids = [
        BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=200), "500000", 1),
        BidRecord("e2", BIDDER_2, T0 + timedelta(seconds=250), "510000", 2),
        BidRecord("e3", BIDDER_1, T0 + timedelta(seconds=350), "520000", 3),
        BidRecord("e4", BIDDER_2, T0 + timedelta(seconds=400), "530000", 4),
        BidRecord("e5", BIDDER_2, T0 + timedelta(seconds=450), "540000", 5),
        BidRecord("e6", BIDDER_1, T0 + timedelta(seconds=500), "550000", 6),
        # Future bid strictly after as_of must be excluded.
        BidRecord("e7", BIDDER_1, T0 + timedelta(seconds=700), "560000", 7),
    ]

    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=bids,
        bidder_history=history,
        category_peer_auctions=peers,
        cutoff_event_version=6,
    )

    assert result.stage == "realtime"
    assert result.excluded_future_bids == 1
    assert result.excluded_future_history_auctions == 0
    assert result.features["bidder_tendency"] == pytest.approx(0.8)
    assert result.features["bidding_ratio"] == pytest.approx(0.5)
    assert result.features["successive_outbidding"] is None
    assert result.features["last_bidding"] == pytest.approx(0.5)
    assert result.features["auction_bids"] == pytest.approx(2.0)  # 6 / 3.0
    assert result.features["auction_starting_price"] == pytest.approx(500000.0)
    assert result.features["early_bidding"] == pytest.approx(1.0)  # 200 < 250
    assert result.features["winning_ratio"] == pytest.approx(0.1)
    assert result.features["auction_duration"] == pytest.approx(1000.0)
    assert result.missing_features == ("successive_outbidding",)
    assert result.support.bidder_history_auctions == 10
    assert result.support.bidder_seller_auctions == 8
    assert result.support.bidder_won_auctions == 1
    assert result.support.prefix_total_bids == 6
    assert result.support.prefix_bidder_bids == 3
    assert result.support.category_peer_auctions == 2
    assert len(to_ordered_vector(result.features)) == 9


def test_case2_post_auction_uses_full_prefix_and_excludes_self_history() -> None:
    history = [
        _hist(1, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=-50),
        _hist(2, seller_id=SELLER_B, winner_id=BIDDER_2, ended_offset_s=-10),
        # Current auction itself with winner must NEVER leak into history.
        HistoricalAuctionRecord(
            auction_id=AUC_ID,
            seller_id=SELLER_A,
            category_id=CAT_WATCH,
            start_time=T0,
            ended_at=T0 + timedelta(seconds=1000),
            winner_id=BIDDER_1,
        ),
        # Future/overlapping auctions ending at or after T0 must be excluded.
        _hist(3, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=0),
        _hist(4, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=100),
    ]
    bids = [
        BidRecord("e1", BIDDER_2, T0 + timedelta(seconds=100), "500000", 1),
        BidRecord("e2", BIDDER_1, T0 + timedelta(seconds=250), "510000", 2),  # exact 25% boundary
        BidRecord("e3", BIDDER_2, T0 + timedelta(seconds=600), "520000", 3),
        BidRecord("e4", BIDDER_1, T0 + timedelta(seconds=950), "530000", 4),
    ]

    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="post_auction",
        as_of=T0 + timedelta(seconds=1000),
        bids=bids,
        bidder_history=history,
    )

    assert result.stage == "post_auction"
    assert result.excluded_future_history_auctions == 3
    assert result.support.bidder_history_auctions == 2
    assert result.features["bidder_tendency"] == pytest.approx(0.5)
    assert result.features["winning_ratio"] == pytest.approx(0.5)
    assert result.features["bidding_ratio"] == pytest.approx(0.5)
    assert result.features["early_bidding"] == pytest.approx(0.0)  # 250 is NOT < 250
    assert result.features["last_bidding"] == pytest.approx(0.95)
    assert result.features["auction_bids"] is None
    reasons = result.insufficient_data_reasons
    assert reasons["auction_bids"] == "missing_category_baseline"
    assert reasons["bidder_tendency"] == "insufficient_history_lt_5_auctions"
    assert reasons["winning_ratio"] == "insufficient_history_lt_10_auctions"
    assert reasons["bidding_ratio"] == "insufficient_prefix_lt_6_bids"


def test_case3_same_timestamp_tie_break_and_event_dedup() -> None:
    same_time = T0 + timedelta(seconds=300)
    bids = [
        BidRecord("dup-1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),
        BidRecord("dup-1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),
        BidRecord("tie-a", BIDDER_2, same_time, "510000", 2),
        BidRecord("tie-b", BIDDER_1, same_time, "520000", 3),
        BidRecord("tie-c", BIDDER_1, same_time, "530000", 4),
    ]

    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=same_time,
        bids=bids,
        bidder_history=(),
        cutoff_event_version=3,
    )

    # Kept: dup-1 (deduped), tie-a (v2), tie-b (v3). Excluded: tie-c (v4).
    assert result.excluded_future_bids == 1
    assert result.support.prefix_total_bids == 3
    assert result.support.prefix_bidder_bids == 2
    assert result.features["bidding_ratio"] == pytest.approx(2 / 3)


def test_case4_empty_auction_and_complete_empty_history() -> None:
    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="post_auction",
        as_of=T0 + timedelta(seconds=1000),
        bids=(),
        bidder_history=(),
        history_is_complete=True,
    )

    assert result.features["bidder_tendency"] == 0.0
    assert result.features["winning_ratio"] == 0.0
    assert result.features["bidding_ratio"] == 0.0
    assert result.features["last_bidding"] is None
    assert result.features["early_bidding"] is None
    assert result.features["successive_outbidding"] is None
    assert result.insufficient_data_reasons["last_bidding"] == "no_bidder_bids_in_prefix"
    assert result.insufficient_data_reasons["early_bidding"] == "no_bidder_bids_in_prefix"


def test_case5_incomplete_history_and_missing_metadata_stay_none() -> None:
    incomplete_auction = AuctionMetadata(
        auction_id=AUC_ID,
        seller_id=SELLER_A,
        category_id=None,
        starting_price_vnd="not-a-number",
        start_time=T0,
        end_time=T0,  # invalid non-positive duration
    )
    result = extract_runtime_features(
        auction=incomplete_auction,
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0,
        bids=(BidRecord("e1", BIDDER_1, T0, "100000", 1),),
        bidder_history=(_hist(1, seller_id=SELLER_A, winner_id=BIDDER_1),),
        history_is_complete=False,
    )

    assert result.features["bidder_tendency"] is None
    assert result.features["winning_ratio"] is None
    assert result.features["auction_duration"] is None
    assert result.features["last_bidding"] is None
    assert result.features["early_bidding"] is None
    assert result.features["auction_bids"] is None
    assert result.features["auction_starting_price"] is None
    assert result.insufficient_data_reasons["bidder_tendency"] == "missing_historical_projection"
    assert result.insufficient_data_reasons["winning_ratio"] == "missing_historical_projection"
    assert result.insufficient_data_reasons["auction_starting_price"] == "invalid_starting_price"
    assert result.insufficient_data_reasons["auction_bids"] == "missing_category_id"


def test_case6_category_peer_future_excluded_and_zero_mean_returns_none() -> None:
    peers = [
        # Zero bids before elapsed ratio 0.5 (bid at 900s only).
        _hist(201, category_id=CAT_WATCH, ended_offset_s=-200, bid_offsets_s=(900,)),
        # Future peer ending after T0 must be excluded even though it has bids.
        _hist(202, category_id=CAT_WATCH, ended_offset_s=50, bid_offsets_s=(10, 20, 30)),
    ]
    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=(BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),),
        bidder_history=(),
        category_peer_auctions=peers,
    )

    assert result.support.category_peer_auctions == 1
    assert result.features["auction_bids"] is None
    assert result.insufficient_data_reasons["auction_bids"] == "zero_category_baseline_mean"


def test_one_bid_prefix_is_valid_and_records_missing_data() -> None:
    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=100),
        bids=(BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),),
        bidder_history=(),
    )

    assert result.support.prefix_total_bids == 1
    assert result.support.prefix_bidder_bids == 1
    assert result.features["bidding_ratio"] == pytest.approx(1.0)
    assert result.features["last_bidding"] == pytest.approx(0.1)
    assert result.features["early_bidding"] == pytest.approx(1.0)
    assert result.features["successive_outbidding"] is None
    assert result.insufficient_data_reasons["bidding_ratio"] == ("insufficient_prefix_lt_6_bids")


@pytest.mark.parametrize(
    ("as_of", "expected_prefix", "excluded_future"),
    [
        (T0 + timedelta(seconds=500), 3, 3),
        (T0 + timedelta(seconds=1000), 5, 1),
        (T0 + timedelta(seconds=1001), 6, 0),
    ],
)
def test_time_boundaries_include_exact_start_as_of_and_end(
    as_of: datetime,
    expected_prefix: int,
    excluded_future: int,
) -> None:
    bids = (
        BidRecord("start", BIDDER_1, T0, "500000", 1),
        BidRecord("before", BIDDER_2, T0 + timedelta(seconds=499), "510000", 2),
        BidRecord("exact", BIDDER_1, T0 + timedelta(seconds=500), "520000", 3),
        BidRecord("after", BIDDER_2, T0 + timedelta(seconds=501), "530000", 4),
        BidRecord("ended", BIDDER_1, T0 + timedelta(seconds=1000), "540000", 5),
        BidRecord("past-end", BIDDER_2, T0 + timedelta(seconds=1001), "550000", 6),
    )

    result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=as_of,
        bids=bids,
        bidder_history=(),
    )

    assert result.support.prefix_total_bids == expected_prefix
    assert result.excluded_future_bids == excluded_future


def test_future_history_does_not_change_features_support_or_reasons() -> None:
    base_history = (
        _hist(1, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=-100),
        _hist(2, seller_id=SELLER_A, winner_id=BIDDER_2, ended_offset_s=-50),
    )
    future_history = (
        *base_history,
        _hist(3, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=0),
        _hist(4, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=100),
    )
    baseline = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=(BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),),
        bidder_history=base_history,
    )
    with_future = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=(BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),),
        bidder_history=future_history,
    )

    assert with_future.features == baseline.features
    assert with_future.support == baseline.support
    assert with_future.missing_features == baseline.missing_features
    assert with_future.insufficient_data_reasons == baseline.insufficient_data_reasons
    assert with_future.excluded_future_history_auctions == 2


def test_input_order_and_mutation_are_invariant() -> None:
    bids = [
        BidRecord("e1", BIDDER_1, T0 + timedelta(seconds=100), "500000", 1),
        BidRecord("e2", BIDDER_2, T0 + timedelta(seconds=200), "510000", 2),
        BidRecord("e3", BIDDER_1, T0 + timedelta(seconds=300), "520000", 3),
    ]
    history = [
        _hist(1, seller_id=SELLER_A, winner_id=BIDDER_1, ended_offset_s=-100),
        _hist(2, seller_id=SELLER_A, winner_id=BIDDER_2, ended_offset_s=-50),
    ]
    bids_before = list(bids)
    history_before = list(history)

    forward = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=bids,
        bidder_history=history,
    )
    reversed_result = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=500),
        bids=list(reversed(bids)),
        bidder_history=list(reversed(history)),
    )

    assert reversed_result.features == forward.features
    assert reversed_result.support == forward.support
    assert reversed_result.missing_features == forward.missing_features
    assert reversed_result.insufficient_data_reasons == forward.insufficient_data_reasons
    assert bids == bids_before
    assert history == history_before


def test_last_bidding_clamps_to_unit_interval_and_rejects_naive_datetime() -> None:
    bids = (BidRecord("e1", BIDDER_1, T0 - timedelta(seconds=50), "500000", 1),)
    clamped = extract_runtime_features(
        auction=_base_auction(),
        bidder_id=BIDDER_1,
        stage="realtime",
        as_of=T0 + timedelta(seconds=100),
        bids=bids,
        bidder_history=(),
    )
    assert clamped.features["last_bidding"] == 0.0
    assert clamped.features["early_bidding"] == 1.0

    with pytest.raises(ValueError, match="timezone-aware"):
        extract_runtime_features(
            auction=_base_auction(),
            bidder_id=BIDDER_1,
            stage="realtime",
            as_of=datetime(2026, 12, 1, 10, 5, 0),  # naive
            bids=(),
            bidder_history=(),
        )


def test_extract_uci_row_shares_normalizer_and_excludes_ids() -> None:
    row = {
        "Record_ID": "1",
        "Auction_ID": "732",
        "Bidder_ID": "_***i",
        "Bidder_Tendency": "0.2",
        "Bidding_Ratio": "0.4",
        "Successive_Outbidding": "0.5",
        "Last_Bidding": "1.2",  # clamped to 1.0 by shared normalizer
        "Auction_Bids": "0",
        "Starting_Price_Average": "0.993592814",
        "Early_Bidding": "0.0000277778",
        "Winning_Ratio": "0.666666667",
        "Auction_Duration": "5",
        "Class": "1",
    }

    result, group_id, label = extract_uci_row(row)
    assert group_id == "732"
    assert label == 1
    assert result.stage == "uci_offline"
    assert tuple(result.features.keys()) == FEATURE_NAMES
    for forbidden in (*UCI_ID_COLUMNS, UCI_LABEL_COLUMN):
        assert forbidden not in result.features
    assert result.features["last_bidding"] == 1.0
    assert result.features["auction_duration"] == 5.0
    assert to_ordered_vector(result.features)[0] == pytest.approx(0.2)


def test_normalize_feature_map_rejects_id_keys_and_preserves_none() -> None:
    with pytest.raises(ValueError, match="Auction_ID"):
        normalize_feature_map({"Auction_ID": "732"}, source="uci_offline")

    normalized, reasons = normalize_feature_map(
        {
            "bidder_tendency": float("nan"),
            "bidding_ratio": None,
            "successive_outbidding": "inf",
            "last_bidding": "0.4",
            "auction_bids": "1.5",
            "auction_starting_price": "100000",
            "early_bidding": "1",
            "winning_ratio": "-0.1",
            "auction_duration": "3600",
        },
        source="realtime",
    )
    assert normalized["bidder_tendency"] is None
    assert reasons["bidder_tendency"] == "non_finite_value"
    assert normalized["bidding_ratio"] is None
    assert reasons["bidding_ratio"] == "missing_value"
    assert normalized["successive_outbidding"] is None
    assert reasons["successive_outbidding"] == "non_finite_value"
    assert normalized["winning_ratio"] == 0.0
    assert normalized["auction_starting_price"] == 100000.0


def test_runtime_uci_compatibility_covers_all_9_features() -> None:
    assert tuple(RUNTIME_UCI_COMPATIBILITY.keys()) == FEATURE_NAMES
    assert RUNTIME_UCI_COMPATIBILITY["successive_outbidding"].runtime_available is False
    assert (
        RUNTIME_UCI_COMPATIBILITY["successive_outbidding"].parity_status
        == "unavailable_in_runtime_v1"
    )
    assert RUNTIME_UCI_COMPATIBILITY["auction_starting_price"].parity_status == "scale_mismatch"
    assert RUNTIME_UCI_COMPATIBILITY["auction_duration"].parity_status == "scale_mismatch"
