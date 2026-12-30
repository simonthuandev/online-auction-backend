from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

ScoringStage = Literal["realtime", "post_auction"]
FeatureSource = Literal["uci_offline", "realtime", "post_auction"]
ParityStatus = Literal["compatible", "scale_mismatch", "unavailable_in_runtime_v1"]

FEATURE_NAMES: tuple[str, ...] = (
    "bidder_tendency",
    "bidding_ratio",
    "successive_outbidding",
    "last_bidding",
    "auction_bids",
    "auction_starting_price",
    "early_bidding",
    "winning_ratio",
    "auction_duration",
)

UCI_ID_COLUMNS: tuple[str, ...] = ("Record_ID", "Auction_ID", "Bidder_ID")
UCI_LABEL_COLUMN = "Class"

UCI_TO_CANONICAL_FEATURE_MAP: dict[str, str] = {
    "Bidder_Tendency": "bidder_tendency",
    "Bidding_Ratio": "bidding_ratio",
    "Successive_Outbidding": "successive_outbidding",
    "Last_Bidding": "last_bidding",
    "Auction_Bids": "auction_bids",
    "Starting_Price_Average": "auction_starting_price",
    "Early_Bidding": "early_bidding",
    "Winning_Ratio": "winning_ratio",
    "Auction_Duration": "auction_duration",
}

_UNIT_INTERVAL_FEATURES = frozenset(
    {
        "bidder_tendency",
        "bidding_ratio",
        "last_bidding",
        "early_bidding",
        "winning_ratio",
    }
)
_NON_NEGATIVE_FEATURES = frozenset(
    {
        "successive_outbidding",
        "auction_bids",
        "auction_starting_price",
        "auction_duration",
    }
)
_FORBIDDEN_FEATURE_KEYS = frozenset({*UCI_ID_COLUMNS, UCI_LABEL_COLUMN})
_POSITIVE_INT_RE = re.compile(r"^[1-9][0-9]*$")

# D01 minimum history / prefix support thresholds for rule scoring (F15/F17).
MIN_HISTORY_AUCTIONS_FOR_TENDENCY = 5
MIN_PREFIX_BIDS_FOR_RATIO = 6
MIN_HISTORY_AUCTIONS_FOR_WINNING = 10

# Canonical non-null 8-feature schema for runtime ML inference & training (fraud-runtime-v2).
# `successive_outbidding` is dropped because auction-service rejects consecutive leader bids.
ML_SCHEMA_VERSION = "fraud-runtime-v2"
ML_FEATURE_NAMES: tuple[str, ...] = (
    "bidder_tendency",
    "bidding_ratio",
    "last_bidding",
    "auction_bids",
    "auction_starting_price",
    "early_bidding",
    "winning_ratio",
    "auction_duration",
)
ML_FEATURE_UNITS: dict[str, str] = {
    "bidder_tendency": "ratio_[0,1]",
    "bidding_ratio": "ratio_[0,1]",
    "last_bidding": "progress_ratio_[0,1]",
    "auction_bids": "ratio_vs_category_peer_mean",
    "auction_starting_price": "log1p_vnd",
    "early_bidding": "progress_ratio_[0,1]",
    "winning_ratio": "ratio_[0,1]",
    "auction_duration": "hours",
}
ML_FEATURE_SCHEMA: dict[str, object] = {
    "schema_version": ML_SCHEMA_VERSION,
    "features": [{"name": name, "unit": ML_FEATURE_UNITS[name]} for name in ML_FEATURE_NAMES],
}


@dataclass(frozen=True)
class FeatureCompatibilitySpec:
    canonical_name: str
    uci_column: str
    uci_unit: str
    runtime_unit: str
    runtime_available: bool
    parity_status: ParityStatus
    notes: str


RUNTIME_UCI_COMPATIBILITY: dict[str, FeatureCompatibilitySpec] = {
    "bidder_tendency": FeatureCompatibilitySpec(
        canonical_name="bidder_tendency",
        uci_column="Bidder_Tendency",
        uci_unit="ratio_[0,1]",
        runtime_unit="ratio_[0,1]",
        runtime_available=True,
        parity_status="compatible",
        notes=(
            "Historical auctions with this seller divided by total historical auctions "
            "ended strictly before current startTime."
        ),
    ),
    "bidding_ratio": FeatureCompatibilitySpec(
        canonical_name="bidding_ratio",
        uci_column="Bidding_Ratio",
        uci_unit="ratio_[0,1]",
        runtime_unit="ratio_[0,1]",
        runtime_available=True,
        parity_status="compatible",
        notes="Bidder bids in prefix divided by total valid bids in prefix.",
    ),
    "successive_outbidding": FeatureCompatibilitySpec(
        canonical_name="successive_outbidding",
        uci_column="Successive_Outbidding",
        uci_unit="discrete_{0,0.5,1}",
        runtime_unit="null",
        runtime_available=False,
        parity_status="unavailable_in_runtime_v1",
        notes=(
            "Runtime v1 always outputs null because Auction rejects consecutive bids "
            "from the current leader."
        ),
    ),
    "last_bidding": FeatureCompatibilitySpec(
        canonical_name="last_bidding",
        uci_column="Last_Bidding",
        uci_unit="progress_ratio_[0,1]",
        runtime_unit="progress_ratio_[0,1]",
        runtime_available=True,
        parity_status="compatible",
        notes="Clamped (lastBidAt - startTime) / (endTime - startTime) in [0, 1].",
    ),
    "auction_bids": FeatureCompatibilitySpec(
        canonical_name="auction_bids",
        uci_column="Auction_Bids",
        uci_unit="normalized_ratio_[0,1]",
        runtime_unit="ratio_vs_category_peer_mean",
        runtime_available=True,
        parity_status="scale_mismatch",
        notes=(
            "Runtime divides prefix total bids by mean historical same-category peer bids "
            "at the same elapsed duration ratio; null when baseline is missing or zero."
        ),
    ),
    "auction_starting_price": FeatureCompatibilitySpec(
        canonical_name="auction_starting_price",
        uci_column="Starting_Price_Average",
        uci_unit="normalized_ratio_[0,1]",
        runtime_unit="integer_vnd",
        runtime_available=True,
        parity_status="scale_mismatch",
        notes=(
            "UCI stores normalized starting price average in [0, 1], whereas runtime "
            "uses positive integer VND."
        ),
    ),
    "early_bidding": FeatureCompatibilitySpec(
        canonical_name="early_bidding",
        uci_column="Early_Bidding",
        uci_unit="progress_ratio_[0,1]",
        runtime_unit="binary_{0,1}",
        runtime_available=True,
        parity_status="scale_mismatch",
        notes=(
            "UCI stores continuous early progress in [0, 1]; runtime v1 outputs 1.0 if "
            "first bid is strictly before 25% of auction duration, else 0.0."
        ),
    ),
    "winning_ratio": FeatureCompatibilitySpec(
        canonical_name="winning_ratio",
        uci_column="Winning_Ratio",
        uci_unit="ratio_[0,1]",
        runtime_unit="ratio_[0,1]",
        runtime_available=True,
        parity_status="compatible",
        notes="Historical auctions won by bidder divided by historical auctions participated.",
    ),
    "auction_duration": FeatureCompatibilitySpec(
        canonical_name="auction_duration",
        uci_column="Auction_Duration",
        uci_unit="days",
        runtime_unit="seconds",
        runtime_available=True,
        parity_status="scale_mismatch",
        notes="UCI stores duration in days while runtime uses duration in seconds.",
    ),
}


@dataclass(frozen=True)
class BidRecord:
    event_id: str
    bidder_id: str
    bid_time: datetime
    amount_vnd: str | None = None
    event_version: int | None = None


@dataclass(frozen=True)
class AuctionMetadata:
    auction_id: str
    seller_id: str | None
    category_id: str | None
    starting_price_vnd: str | None
    start_time: datetime | None
    end_time: datetime | None


@dataclass(frozen=True)
class HistoricalAuctionRecord:
    auction_id: str
    seller_id: str | None
    category_id: str | None
    start_time: datetime | None
    ended_at: datetime | None
    winner_id: str | None
    bidder_participated: bool = True
    bid_times: tuple[datetime, ...] | None = None


@dataclass(frozen=True)
class FeatureSupportCounts:
    bidder_history_auctions: int
    bidder_seller_auctions: int
    bidder_won_auctions: int
    prefix_total_bids: int
    prefix_bidder_bids: int
    category_peer_auctions: int


@dataclass(frozen=True)
class FeatureVectorResult:
    features: dict[str, float | None]
    missing_features: tuple[str, ...]
    insufficient_data_reasons: dict[str, str]
    support: FeatureSupportCounts
    stage: FeatureSource
    as_of: datetime | None
    excluded_future_bids: int
    excluded_future_history_auctions: int


def _to_utc(value: datetime, *, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _parse_positive_vnd(raw: str | None) -> tuple[float | None, str | None]:
    if raw is None:
        return None, "missing_starting_price"
    cleaned = raw.strip()
    if not cleaned:
        return None, "missing_starting_price"
    if not _POSITIVE_INT_RE.match(cleaned):
        return None, "invalid_starting_price"
    return float(int(cleaned)), None


def _coerce_numeric(raw: object) -> tuple[float | None, str | None]:
    if raw is None:
        return None, "missing_value"
    if isinstance(raw, bool):
        return None, "invalid_numeric_value"
    if isinstance(raw, int | float):
        parsed = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned or cleaned.lower() in {"na", "n/a", "null", "none", "nan"}:
            return None, "missing_value"
        try:
            parsed = float(cleaned)
        except ValueError:
            return None, "invalid_numeric_value"
    else:
        return None, "invalid_numeric_value"

    if not math.isfinite(parsed):
        return None, "non_finite_value"
    return parsed, None


def normalize_feature_map(
    raw: Mapping[str, object],
    *,
    source: FeatureSource,
) -> tuple[dict[str, float | None], dict[str, str]]:
    """Shared train/runtime feature normalizer preserving None for missing values."""
    forbidden = sorted(key for key in raw if key in _FORBIDDEN_FEATURE_KEYS)
    if forbidden:
        raise ValueError(
            f"ID or label columns must not enter feature matrix: {', '.join(forbidden)}"
        )

    unexpected = sorted(key for key in raw if key not in FEATURE_NAMES)
    if unexpected:
        raise ValueError(f"Unexpected feature keys for {source}: {', '.join(unexpected)}")

    normalized: dict[str, float | None] = {}
    reasons: dict[str, str] = {}

    for name in FEATURE_NAMES:
        parsed, error_reason = _coerce_numeric(raw.get(name))
        if parsed is None:
            normalized[name] = None
            reasons[name] = error_reason or "missing_value"
            continue

        if name in _UNIT_INTERVAL_FEATURES:
            normalized[name] = _clamp(parsed, 0.0, 1.0)
        elif name in _NON_NEGATIVE_FEATURES:
            normalized[name] = max(0.0, parsed)
        else:
            normalized[name] = parsed

    return normalized, reasons


def to_ordered_vector(features: Mapping[str, float | None]) -> list[float | None]:
    """Return the 9 features in canonical FEATURE_NAMES order for train/inference."""
    return [features[name] for name in FEATURE_NAMES]


def extract_uci_row(row: Mapping[str, object]) -> tuple[FeatureVectorResult, str, int]:
    """Extract canonical feature vector, Auction_ID group key, and binary Class label."""
    if "Auction_ID" not in row or row["Auction_ID"] is None:
        raise ValueError("UCI row is missing required Auction_ID group key")
    auction_group_id = str(row["Auction_ID"]).strip()
    if not auction_group_id:
        raise ValueError("UCI row has empty Auction_ID group key")

    if UCI_LABEL_COLUMN not in row or row[UCI_LABEL_COLUMN] is None:
        raise ValueError(f"UCI row is missing required {UCI_LABEL_COLUMN} label")
    raw_label = str(row[UCI_LABEL_COLUMN]).strip()
    if raw_label not in {"0", "1"}:
        raise ValueError(f"Invalid binary label {raw_label!r} in UCI row")
    label = int(raw_label)

    mapped_raw: dict[str, object] = {
        canonical_name: row.get(uci_col)
        for uci_col, canonical_name in UCI_TO_CANONICAL_FEATURE_MAP.items()
    }
    normalized, reasons = normalize_feature_map(mapped_raw, source="uci_offline")
    missing_features = tuple(name for name in FEATURE_NAMES if normalized[name] is None)

    result = FeatureVectorResult(
        features=normalized,
        missing_features=missing_features,
        insufficient_data_reasons=reasons,
        support=FeatureSupportCounts(
            bidder_history_auctions=0,
            bidder_seller_auctions=0,
            bidder_won_auctions=0,
            prefix_total_bids=0,
            prefix_bidder_bids=0,
            category_peer_auctions=0,
        ),
        stage="uci_offline",
        as_of=None,
        excluded_future_bids=0,
        excluded_future_history_auctions=0,
    )
    return result, auction_group_id, label


def _deduplicate_bids(bids: Sequence[BidRecord]) -> list[tuple[BidRecord, datetime]]:
    by_event_id: dict[str, tuple[BidRecord, datetime]] = {}
    for bid in bids:
        bid_time_utc = _to_utc(bid.bid_time, field_name="bid.bid_time")
        candidate_key = (bid_time_utc, bid.event_version if bid.event_version is not None else 0)
        existing = by_event_id.get(bid.event_id)
        if existing is None:
            by_event_id[bid.event_id] = (bid, bid_time_utc)
            continue
        existing_bid, existing_time = existing
        existing_key = (
            existing_time,
            existing_bid.event_version if existing_bid.event_version is not None else 0,
        )
        if candidate_key < existing_key:
            by_event_id[bid.event_id] = (bid, bid_time_utc)
    return list(by_event_id.values())


def _deduplicate_auctions(
    records: Sequence[HistoricalAuctionRecord],
) -> list[HistoricalAuctionRecord]:
    by_auction_id: dict[str, HistoricalAuctionRecord] = {}
    for record in records:
        by_auction_id.setdefault(record.auction_id, record)
    return list(by_auction_id.values())


def _compute_auction_bids_ratio(
    *,
    auction: AuctionMetadata,
    start_time_utc: datetime | None,
    duration_seconds: float | None,
    as_of_utc: datetime,
    prefix_total_bids: int,
    category_peer_auctions: Sequence[HistoricalAuctionRecord],
) -> tuple[float | None, int, str | None]:
    if not auction.category_id:
        return None, 0, "missing_category_id"
    if start_time_utc is None or duration_seconds is None:
        return None, 0, "missing_or_invalid_auction_duration"

    elapsed_ratio = _clamp(
        (as_of_utc - start_time_utc).total_seconds() / duration_seconds,
        0.0,
        1.0,
    )

    peer_counts: list[int] = []
    for peer in _deduplicate_auctions(category_peer_auctions):
        if peer.auction_id == auction.auction_id:
            continue
        if peer.category_id != auction.category_id:
            continue
        if peer.ended_at is None or peer.start_time is None or peer.bid_times is None:
            continue
        peer_start_utc = _to_utc(peer.start_time, field_name="peer.start_time")
        peer_end_utc = _to_utc(peer.ended_at, field_name="peer.ended_at")
        if peer_end_utc >= start_time_utc:
            continue
        peer_duration = (peer_end_utc - peer_start_utc).total_seconds()
        if peer_duration <= 0.0:
            continue
        peer_cutoff = peer_start_utc + timedelta(seconds=elapsed_ratio * peer_duration)
        count_in_window = 0
        for raw_bid_time in peer.bid_times:
            bid_time_utc = _to_utc(raw_bid_time, field_name="peer.bid_times")
            if peer_start_utc <= bid_time_utc <= peer_cutoff:
                count_in_window += 1
        peer_counts.append(count_in_window)

    if not peer_counts:
        return None, 0, "missing_category_baseline"

    mean_peer_bids = sum(peer_counts) / len(peer_counts)
    if mean_peer_bids <= 0.0:
        return None, len(peer_counts), "zero_category_baseline_mean"

    return prefix_total_bids / mean_peer_bids, len(peer_counts), None


def extract_runtime_features(
    *,
    auction: AuctionMetadata,
    bidder_id: str,
    stage: ScoringStage,
    as_of: datetime,
    bids: Sequence[BidRecord],
    bidder_history: Sequence[HistoricalAuctionRecord],
    history_is_complete: bool = True,
    category_peer_auctions: Sequence[HistoricalAuctionRecord] = (),
    cutoff_event_version: int | None = None,
) -> FeatureVectorResult:
    """Compute the 9 D01 fraud features strictly from data available at `as_of`."""
    as_of_utc = _to_utc(as_of, field_name="as_of")
    start_time_utc = (
        _to_utc(auction.start_time, field_name="auction.start_time")
        if auction.start_time is not None
        else None
    )
    end_time_utc = (
        _to_utc(auction.end_time, field_name="auction.end_time")
        if auction.end_time is not None
        else None
    )

    duration_seconds: float | None = None
    if start_time_utc is not None and end_time_utc is not None:
        delta = (end_time_utc - start_time_utc).total_seconds()
        if delta > 0.0:
            duration_seconds = delta

    # 1. Deduplicate and filter bid prefix strictly up to as_of (with optional version tie-break).
    prefix_bids: list[tuple[BidRecord, datetime]] = []
    excluded_future_bids = 0
    for bid, bid_time_utc in _deduplicate_bids(bids):
        if bid_time_utc < as_of_utc:
            prefix_bids.append((bid, bid_time_utc))
        elif bid_time_utc == as_of_utc and (
            cutoff_event_version is None
            or bid.event_version is None
            or bid.event_version <= cutoff_event_version
        ):
            prefix_bids.append((bid, bid_time_utc))
        else:
            excluded_future_bids += 1

    bidder_bid_times = sorted(
        bid_time_utc for bid, bid_time_utc in prefix_bids if bid.bidder_id == bidder_id
    )
    prefix_total_bids = len(prefix_bids)
    prefix_bidder_bids = len(bidder_bid_times)

    # 2. Filter bidder historical auctions strictly ending BEFORE current auction startTime.
    eligible_history: list[HistoricalAuctionRecord] = []
    excluded_future_history = 0
    for record in _deduplicate_auctions(bidder_history):
        if record.auction_id == auction.auction_id:
            excluded_future_history += 1
            continue
        if record.ended_at is None:
            excluded_future_history += 1
            continue
        ended_at_utc = _to_utc(record.ended_at, field_name="history.ended_at")
        if start_time_utc is not None and ended_at_utc >= start_time_utc:
            excluded_future_history += 1
            continue
        if not record.bidder_participated:
            continue
        eligible_history.append(record)

    bidder_history_auctions = len(eligible_history)
    bidder_seller_auctions = (
        sum(1 for rec in eligible_history if rec.seller_id == auction.seller_id)
        if auction.seller_id is not None
        else 0
    )
    bidder_won_auctions = sum(1 for rec in eligible_history if rec.winner_id == bidder_id)

    # 3. Compute raw 9 features + explicit insufficiency reasons.
    raw_features: dict[str, object] = {}
    explicit_reasons: dict[str, str] = {}

    if start_time_utc is None:
        raw_features["bidder_tendency"] = None
        explicit_reasons["bidder_tendency"] = "missing_auction_start_time"
    elif not history_is_complete:
        raw_features["bidder_tendency"] = None
        explicit_reasons["bidder_tendency"] = "missing_historical_projection"
    elif auction.seller_id is None:
        raw_features["bidder_tendency"] = None
        explicit_reasons["bidder_tendency"] = "missing_seller_id"
    elif bidder_history_auctions == 0:
        raw_features["bidder_tendency"] = 0.0
        explicit_reasons["bidder_tendency"] = "insufficient_history_lt_5_auctions"
    else:
        raw_features["bidder_tendency"] = bidder_seller_auctions / bidder_history_auctions
        if bidder_history_auctions < MIN_HISTORY_AUCTIONS_FOR_TENDENCY:
            explicit_reasons["bidder_tendency"] = "insufficient_history_lt_5_auctions"

    raw_features["bidding_ratio"] = (
        prefix_bidder_bids / prefix_total_bids if prefix_total_bids > 0 else 0.0
    )
    if prefix_total_bids < MIN_PREFIX_BIDS_FOR_RATIO:
        explicit_reasons["bidding_ratio"] = "insufficient_prefix_lt_6_bids"

    raw_features["successive_outbidding"] = None
    explicit_reasons["successive_outbidding"] = (
        "unavailable_in_runtime_v1_auction_rejects_consecutive_leader_bid"
    )

    if start_time_utc is None or duration_seconds is None:
        raw_features["last_bidding"] = None
        explicit_reasons["last_bidding"] = "missing_or_invalid_auction_duration"
    elif not bidder_bid_times:
        raw_features["last_bidding"] = None
        explicit_reasons["last_bidding"] = "no_bidder_bids_in_prefix"
    else:
        last_progress = (bidder_bid_times[-1] - start_time_utc).total_seconds() / duration_seconds
        raw_features["last_bidding"] = _clamp(last_progress, 0.0, 1.0)

    auction_bids_val, peer_count, auction_bids_reason = _compute_auction_bids_ratio(
        auction=auction,
        start_time_utc=start_time_utc,
        duration_seconds=duration_seconds,
        as_of_utc=as_of_utc,
        prefix_total_bids=prefix_total_bids,
        category_peer_auctions=category_peer_auctions,
    )
    raw_features["auction_bids"] = auction_bids_val
    if auction_bids_reason is not None:
        explicit_reasons["auction_bids"] = auction_bids_reason

    starting_price_val, starting_price_reason = _parse_positive_vnd(auction.starting_price_vnd)
    raw_features["auction_starting_price"] = starting_price_val
    if starting_price_reason is not None:
        explicit_reasons["auction_starting_price"] = starting_price_reason

    if start_time_utc is None or duration_seconds is None:
        raw_features["early_bidding"] = None
        explicit_reasons["early_bidding"] = "missing_or_invalid_auction_duration"
    elif not bidder_bid_times:
        raw_features["early_bidding"] = None
        explicit_reasons["early_bidding"] = "no_bidder_bids_in_prefix"
    else:
        first_elapsed = (bidder_bid_times[0] - start_time_utc).total_seconds()
        raw_features["early_bidding"] = 1.0 if first_elapsed < 0.25 * duration_seconds else 0.0

    if start_time_utc is None:
        raw_features["winning_ratio"] = None
        explicit_reasons["winning_ratio"] = "missing_auction_start_time"
    elif not history_is_complete:
        raw_features["winning_ratio"] = None
        explicit_reasons["winning_ratio"] = "missing_historical_projection"
    elif bidder_history_auctions == 0:
        raw_features["winning_ratio"] = 0.0
        explicit_reasons["winning_ratio"] = "insufficient_history_lt_10_auctions"
    else:
        raw_features["winning_ratio"] = bidder_won_auctions / bidder_history_auctions
        if bidder_history_auctions < MIN_HISTORY_AUCTIONS_FOR_WINNING:
            explicit_reasons["winning_ratio"] = "insufficient_history_lt_10_auctions"

    raw_features["auction_duration"] = duration_seconds
    if duration_seconds is None:
        explicit_reasons["auction_duration"] = "missing_or_invalid_auction_duration"

    normalized, norm_reasons = normalize_feature_map(raw_features, source=stage)
    merged_reasons = {**norm_reasons, **explicit_reasons}
    missing_features = tuple(name for name in FEATURE_NAMES if normalized[name] is None)

    return FeatureVectorResult(
        features=normalized,
        missing_features=missing_features,
        insufficient_data_reasons=merged_reasons,
        support=FeatureSupportCounts(
            bidder_history_auctions=bidder_history_auctions,
            bidder_seller_auctions=bidder_seller_auctions,
            bidder_won_auctions=bidder_won_auctions,
            prefix_total_bids=prefix_total_bids,
            prefix_bidder_bids=prefix_bidder_bids,
            category_peer_auctions=peer_count,
        ),
        stage=stage,
        as_of=as_of_utc,
        excluded_future_bids=excluded_future_bids,
        excluded_future_history_auctions=excluded_future_history,
    )


def _compute_continuous_early_bidding(
    *,
    auction: AuctionMetadata,
    bidder_id: str,
    as_of_utc: datetime,
    bids: Sequence[BidRecord],
    cutoff_event_version: int | None,
) -> float:
    """Compute continuous first-bid progress in [0, 1] from the same bid prefix."""
    if auction.start_time is None or auction.end_time is None:
        return 0.0
    start_time_utc = _to_utc(auction.start_time, field_name="auction.start_time")
    end_time_utc = _to_utc(auction.end_time, field_name="auction.end_time")
    duration_seconds = (end_time_utc - start_time_utc).total_seconds()
    if duration_seconds <= 0.0:
        return 0.0

    first_bid_time: datetime | None = None
    for bid, bid_time_utc in _deduplicate_bids(bids):
        if bid.bidder_id != bidder_id:
            continue
        is_in_prefix = bid_time_utc < as_of_utc or (
            bid_time_utc == as_of_utc
            and (
                cutoff_event_version is None
                or bid.event_version is None
                or bid.event_version <= cutoff_event_version
            )
        )
        if is_in_prefix and (first_bid_time is None or bid_time_utc < first_bid_time):
            first_bid_time = bid_time_utc

    if first_bid_time is None:
        return 0.0
    return _clamp((first_bid_time - start_time_utc).total_seconds() / duration_seconds, 0.0, 1.0)


def to_ml_ordered_vector(features: Mapping[str, float | None]) -> list[float]:
    """Return the 8 canonical non-null ML features in ML_FEATURE_NAMES order."""
    out: list[float] = []
    for name in ML_FEATURE_NAMES:
        val = features.get(name)
        out.append(float(val) if val is not None else 0.0)
    return out


def extract_ml_runtime_features(
    *,
    auction: AuctionMetadata,
    bidder_id: str,
    stage: ScoringStage,
    as_of: datetime,
    bids: Sequence[BidRecord],
    bidder_history: Sequence[HistoricalAuctionRecord],
    history_is_complete: bool = True,
    category_peer_auctions: Sequence[HistoricalAuctionRecord] = (),
    cutoff_event_version: int | None = None,
) -> FeatureVectorResult:
    """Extract the canonical non-null 8-feature vector shared by ML training and inference."""
    base = extract_runtime_features(
        auction=auction,
        bidder_id=bidder_id,
        stage=stage,
        as_of=as_of,
        bids=bids,
        bidder_history=bidder_history,
        history_is_complete=history_is_complete,
        category_peer_auctions=category_peer_auctions,
        cutoff_event_version=cutoff_event_version,
    )
    as_of_utc = base.as_of or _to_utc(as_of, field_name="as_of")
    raw = base.features

    tendency_raw = raw.get("bidder_tendency")
    bidding_ratio_raw = raw.get("bidding_ratio")
    last_bidding_raw = raw.get("last_bidding")
    winning_ratio_raw = raw.get("winning_ratio")
    starting_price_raw = raw.get("auction_starting_price")
    duration_raw = raw.get("auction_duration")
    auction_bids_raw = raw.get("auction_bids")

    ml_features: dict[str, float | None] = {
        "bidder_tendency": float(tendency_raw) if tendency_raw is not None else 0.0,
        "bidding_ratio": float(bidding_ratio_raw) if bidding_ratio_raw is not None else 0.0,
        "last_bidding": float(last_bidding_raw) if last_bidding_raw is not None else 0.0,
        "auction_bids": (
            _clamp(float(auction_bids_raw), 0.0, 10.0) if auction_bids_raw is not None else 1.0
        ),
        "auction_starting_price": (
            math.log1p(float(starting_price_raw)) if starting_price_raw is not None else 0.0
        ),
        "early_bidding": _compute_continuous_early_bidding(
            auction=auction,
            bidder_id=bidder_id,
            as_of_utc=as_of_utc,
            bids=bids,
            cutoff_event_version=cutoff_event_version,
        ),
        "winning_ratio": float(winning_ratio_raw) if winning_ratio_raw is not None else 0.0,
        "auction_duration": float(duration_raw) / 3600.0 if duration_raw is not None else 0.0,
    }

    return FeatureVectorResult(
        features=ml_features,
        missing_features=(),
        insufficient_data_reasons=base.insufficient_data_reasons,
        support=base.support,
        stage=base.stage,
        as_of=base.as_of,
        excluded_future_bids=base.excluded_future_bids,
        excluded_future_history_auctions=base.excluded_future_history_auctions,
    )
