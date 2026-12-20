"""Reproducible fraud behavior simulator compatible with F12 runtime feature extraction."""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from app.fraud.features import AuctionMetadata, BidRecord, HistoricalAuctionRecord

FraudScenario = Literal[
    "solo_shill",
    "colluding_pair",
    "adaptive_shill",
    "suspicious_legit",
    "normal_legit",
]
SplitName = Literal["history", "evaluation"]

DEFAULT_START = datetime(2026, 2, 1, 0, 0, 0, tzinfo=UTC)

AUCTION_FIELDS: tuple[str, ...] = (
    "auctionId",
    "productId",
    "sellerId",
    "categoryId",
    "categoryName",
    "startingPrice",
    "bidIncrement",
    "currency",
    "startTime",
    "endTime",
    "endedAt",
    "winnerId",
    "finalPrice",
    "split",
    "scenarioTag",
)

BID_FIELDS: tuple[str, ...] = (
    "eventId",
    "auctionId",
    "bidderId",
    "amount",
    "bidTime",
    "eventVersion",
)

LABEL_FIELDS: tuple[str, ...] = (
    "auctionId",
    "bidderId",
    "isShill",
    "scenario",
    "archetype",
    "collusionGroupId",
    "split",
)

_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("watches", "Đồng hồ cổ"),
    ("cameras", "Máy ảnh film"),
    ("art", "Tranh sưu tầm"),
)

_AUCTION_DURATION_SECONDS = 4 * 3600
_MIN_STARTING_PRICE_VND = 200_000
_BID_INCREMENT_VND = 20_000


@dataclass(frozen=True)
class FraudSimulationConfig:
    """Deterministic configuration for synthetic shill-bidding generation."""

    seed: int = 42
    history_days: int = 14
    eval_days: int = 7
    start_at: datetime = DEFAULT_START

    def __post_init__(self) -> None:
        if self.start_at.tzinfo is None or self.start_at.utcoffset() is None:
            raise ValueError("start_at must include a timezone offset")
        if self.start_at.astimezone(UTC).microsecond:
            raise ValueError("start_at must use whole seconds")
        if self.history_days < 10:
            raise ValueError("history_days must be at least 10 to satisfy F12 support thresholds")
        if self.eval_days < 3:
            raise ValueError("eval_days must be at least 3")


DEFAULT_FRAUD_SIM_CONFIG = FraudSimulationConfig()


def stable_id(seed: int, kind: str, value: str) -> str:
    """Generate a deterministic UUIDv5 scoped to seed, entity kind, and key."""
    return str(uuid5(NAMESPACE_URL, f"online-auction/F14/v1/{seed}/{kind}/{value}"))


def format_utc(value: datetime) -> str:
    """Format a timezone-aware datetime as UTC ISO 8601 with trailing Z."""
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _detect_git_commit() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return value or None


@dataclass(frozen=True)
class SimulatedAuction:
    """Synthetic auction matching backend Auction & F12 projection metadata."""

    auction_id: str
    product_id: str
    seller_id: str
    category_id: str
    category_name: str
    starting_price_vnd: str
    bid_increment_vnd: str
    currency: str
    start_time: datetime
    end_time: datetime
    ended_at: datetime
    winner_id: str
    final_price_vnd: str
    split: SplitName
    scenario_tag: FraudScenario

    def to_csv_row(self) -> dict[str, str]:
        return {
            "auctionId": self.auction_id,
            "productId": self.product_id,
            "sellerId": self.seller_id,
            "categoryId": self.category_id,
            "categoryName": self.category_name,
            "startingPrice": self.starting_price_vnd,
            "bidIncrement": self.bid_increment_vnd,
            "currency": self.currency,
            "startTime": format_utc(self.start_time),
            "endTime": format_utc(self.end_time),
            "endedAt": format_utc(self.ended_at),
            "winnerId": self.winner_id,
            "finalPrice": self.final_price_vnd,
            "split": self.split,
            "scenarioTag": self.scenario_tag,
        }

    def to_auction_metadata(self) -> AuctionMetadata:
        return AuctionMetadata(
            auction_id=self.auction_id,
            seller_id=self.seller_id,
            category_id=self.category_id,
            starting_price_vnd=self.starting_price_vnd,
            start_time=self.start_time,
            end_time=self.end_time,
        )

    def to_historical_record(
        self,
        *,
        bidder_participated: bool,
        bid_times: tuple[datetime, ...],
    ) -> HistoricalAuctionRecord:
        return HistoricalAuctionRecord(
            auction_id=self.auction_id,
            seller_id=self.seller_id,
            category_id=self.category_id,
            start_time=self.start_time,
            ended_at=self.ended_at,
            winner_id=self.winner_id,
            bidder_participated=bidder_participated,
            bid_times=bid_times,
        )


@dataclass(frozen=True)
class SimulatedBid:
    """Synthetic bid event obeying backend sequential version and price invariants."""

    event_id: str
    auction_id: str
    bidder_id: str
    amount_vnd: str
    bid_time: datetime
    event_version: int

    def to_csv_row(self) -> dict[str, str]:
        return {
            "eventId": self.event_id,
            "auctionId": self.auction_id,
            "bidderId": self.bidder_id,
            "amount": self.amount_vnd,
            "bidTime": format_utc(self.bid_time),
            "eventVersion": str(self.event_version),
        }

    def to_bid_record(self) -> BidRecord:
        return BidRecord(
            event_id=self.event_id,
            bidder_id=self.bidder_id,
            bid_time=self.bid_time,
            amount_vnd=self.amount_vnd,
            event_version=self.event_version,
        )


@dataclass(frozen=True)
class SimulatedLabel:
    """Ground-truth shill label and behavioral scenario tag per (auction, bidder)."""

    auction_id: str
    bidder_id: str
    is_shill: int
    scenario: FraudScenario
    archetype: str
    collusion_group_id: str | None
    split: SplitName

    def to_csv_row(self) -> dict[str, str]:
        return {
            "auctionId": self.auction_id,
            "bidderId": self.bidder_id,
            "isShill": str(self.is_shill),
            "scenario": self.scenario,
            "archetype": self.archetype,
            "collusionGroupId": self.collusion_group_id or "",
            "split": self.split,
        }


@dataclass(frozen=True)
class SimulatedFraudDataset:
    """Complete in-memory fraud simulation dataset with F12 conversion helpers."""

    config: FraudSimulationConfig
    history_start_at: datetime
    eval_start_at: datetime
    auctions: tuple[SimulatedAuction, ...]
    bids: tuple[SimulatedBid, ...]
    labels: tuple[SimulatedLabel, ...]
    manifest: dict[str, object]

    def bids_for_auction(self, auction_id: str) -> tuple[BidRecord, ...]:
        """Return ordered F12 BidRecords belonging to one simulated auction."""
        return tuple(
            bid.to_bid_record()
            for bid in sorted(
                (item for item in self.bids if item.auction_id == auction_id),
                key=lambda item: (item.bid_time, item.event_version, item.event_id),
            )
        )

    def history_for_bidder(self, bidder_id: str) -> tuple[HistoricalAuctionRecord, ...]:
        """Return F12 HistoricalAuctionRecords for auctions where bidder placed a bid."""
        bid_times_by_auction: dict[str, list[datetime]] = defaultdict(list)
        participated_auctions: set[str] = set()
        for bid in self.bids:
            bid_times_by_auction[bid.auction_id].append(bid.bid_time)
            if bid.bidder_id == bidder_id:
                participated_auctions.add(bid.auction_id)

        return tuple(
            auction.to_historical_record(
                bidder_participated=True,
                bid_times=tuple(sorted(bid_times_by_auction[auction.auction_id])),
            )
            for auction in self.auctions
            if auction.auction_id in participated_auctions
        )

    def category_peers(self, category_id: str) -> tuple[HistoricalAuctionRecord, ...]:
        """Return F12 HistoricalAuctionRecords in the given category for peer baseline."""
        bid_times_by_auction: dict[str, list[datetime]] = defaultdict(list)
        for bid in self.bids:
            bid_times_by_auction[bid.auction_id].append(bid.bid_time)

        return tuple(
            auction.to_historical_record(
                bidder_participated=False,
                bid_times=tuple(sorted(bid_times_by_auction[auction.auction_id])),
            )
            for auction in self.auctions
            if auction.category_id == category_id
        )


@dataclass(frozen=True)
class _ActorRegistry:
    categories: tuple[tuple[str, str], ...]
    seller_solo: str
    seller_collusion: str
    seller_adaptive: str
    seller_niche: str
    general_sellers: tuple[str, ...]
    solo_shill: str
    colluder_a: str
    colluder_b: str
    collusion_group_id: str
    adaptive_shill: str
    suspicious_legit: str
    normal_bidders: tuple[str, ...]


def _build_actors(seed: int) -> _ActorRegistry:
    categories = tuple((stable_id(seed, "category", slug), name) for slug, name in _CATEGORIES)
    return _ActorRegistry(
        categories=categories,
        seller_solo=stable_id(seed, "seller", "solo"),
        seller_collusion=stable_id(seed, "seller", "collusion"),
        seller_adaptive=stable_id(seed, "seller", "adaptive"),
        seller_niche=stable_id(seed, "seller", "niche"),
        general_sellers=tuple(stable_id(seed, "seller", f"general-{i}") for i in range(3)),
        solo_shill=stable_id(seed, "bidder", "solo-shill"),
        colluder_a=stable_id(seed, "bidder", "colluder-a"),
        colluder_b=stable_id(seed, "bidder", "colluder-b"),
        collusion_group_id=stable_id(seed, "collusion-group", "pair-1"),
        adaptive_shill=stable_id(seed, "bidder", "adaptive-shill"),
        suspicious_legit=stable_id(seed, "bidder", "suspicious-legit"),
        normal_bidders=tuple(stable_id(seed, "bidder", f"normal-{i}") for i in range(12)),
    )


def _realize_auction(
    *,
    seed: int,
    item_key: str,
    seller_id: str,
    category_id: str,
    category_name: str,
    starting_price: int,
    bid_increment: int,
    start_time: datetime,
    duration_seconds: int,
    split: SplitName,
    scenario_tag: FraudScenario,
    bid_plan: Sequence[tuple[str, int, int]],
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    """Build one auction and validate all Auction backend invariants."""
    if not bid_plan:
        raise ValueError(f"bid_plan for {item_key} must contain at least one bid")

    auction_id = stable_id(seed, "auction", item_key)
    product_id = stable_id(seed, "product", item_key)
    end_time = start_time + timedelta(seconds=duration_seconds)
    ended_at = end_time + timedelta(seconds=1)

    bids: list[SimulatedBid] = []
    leading_bidder: str | None = None
    current_price = starting_price
    last_time = start_time - timedelta(seconds=1)
    participants: list[str] = []
    seen_participants: set[str] = set()

    for version, (bidder_id, offset_seconds, step_multiplier) in enumerate(bid_plan, start=1):
        if bidder_id == seller_id:
            raise ValueError(f"Seller {seller_id} cannot bid on own auction {auction_id}")
        if bidder_id == leading_bidder:
            raise ValueError(f"Consecutive bid by leader {bidder_id} in auction {auction_id}")
        if not 0 <= offset_seconds < duration_seconds:
            raise ValueError(f"Bid offset {offset_seconds} outside [0, {duration_seconds})")

        bid_time = start_time + timedelta(seconds=offset_seconds)
        if bid_time <= last_time:
            raise ValueError(f"Non-monotonic bid_time in auction {auction_id}")

        if step_multiplier < 1 and version > 1:
            raise ValueError("Subsequent bids must increase by at least 1 bid_increment")
        amount = starting_price if version == 1 else current_price + step_multiplier * bid_increment
        if amount < starting_price:
            raise ValueError("Bid amount cannot be below starting_price")

        bids.append(
            SimulatedBid(
                event_id=stable_id(seed, "bid-event", f"{item_key}/{version}"),
                auction_id=auction_id,
                bidder_id=bidder_id,
                amount_vnd=str(amount),
                bid_time=bid_time,
                event_version=version,
            )
        )
        leading_bidder = bidder_id
        current_price = amount
        last_time = bid_time
        if bidder_id not in seen_participants:
            seen_participants.add(bidder_id)
            participants.append(bidder_id)

    assert leading_bidder is not None
    auction = SimulatedAuction(
        auction_id=auction_id,
        product_id=product_id,
        seller_id=seller_id,
        category_id=category_id,
        category_name=category_name,
        starting_price_vnd=str(starting_price),
        bid_increment_vnd=str(bid_increment),
        currency="VND",
        start_time=start_time,
        end_time=end_time,
        ended_at=ended_at,
        winner_id=leading_bidder,
        final_price_vnd=str(current_price),
        split=split,
        scenario_tag=scenario_tag,
    )

    labels: list[SimulatedLabel] = []
    for bidder_id in participants:
        is_shill, scenario, archetype, group_id = actor_labels.get(
            bidder_id,
            (0, "normal_legit", "normal_buyer", None),
        )
        labels.append(
            SimulatedLabel(
                auction_id=auction_id,
                bidder_id=bidder_id,
                is_shill=is_shill,
                scenario=scenario,
                archetype=archetype,
                collusion_group_id=group_id,
                split=split,
            )
        )
    return auction, bids, labels


def _pick_normals(rng: Random, normals: Sequence[str], count: int) -> list[str]:
    return rng.sample(list(normals), k=count)


def _simulate_solo_shill_auction(
    *,
    config: FraudSimulationConfig,
    rng: Random,
    actors: _ActorRegistry,
    item_key: str,
    start_time: datetime,
    split: SplitName,
    category_idx: int,
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    cat_id, cat_name = actors.categories[category_idx]
    n1, n2, n3 = _pick_normals(rng, actors.normal_bidders, 3)
    # Solo shill enters early (< 25% of 14400s = 3600s), places 4 of 7 bids, then withdraws.
    plan = [
        (actors.solo_shill, 300 + rng.randint(0, 180), 1),
        (n1, 1_800 + rng.randint(0, 300), 1),
        (actors.solo_shill, 3_600 + rng.randint(0, 300), 1),
        (n2, 5_400 + rng.randint(0, 300), 1),
        (actors.solo_shill, 7_200 + rng.randint(0, 300), 1),
        (n1, 9_000 + rng.randint(0, 300), 1),
        (actors.solo_shill, 10_800 + rng.randint(0, 300), 1),
        (n3, 12_600 + rng.randint(0, 600), 1),
    ]
    return _realize_auction(
        seed=config.seed,
        item_key=item_key,
        seller_id=actors.seller_solo,
        category_id=cat_id,
        category_name=cat_name,
        starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 5) * 50_000,
        bid_increment=_BID_INCREMENT_VND,
        start_time=start_time,
        duration_seconds=_AUCTION_DURATION_SECONDS,
        split=split,
        scenario_tag="solo_shill",
        bid_plan=plan,
        actor_labels=actor_labels,
    )


def _simulate_colluding_pair_auction(
    *,
    config: FraudSimulationConfig,
    rng: Random,
    actors: _ActorRegistry,
    item_key: str,
    start_time: datetime,
    split: SplitName,
    category_idx: int,
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    cat_id, cat_name = actors.categories[category_idx]
    n1, n2 = _pick_normals(rng, actors.normal_bidders, 2)
    # Two colluding accounts alternate directly (A -> B -> A -> B) while genuine buyers win.
    plan = [
        (actors.colluder_a, 450 + rng.randint(0, 120), 1),
        (actors.colluder_b, 1_100 + rng.randint(0, 120), 1),
        (n1, 2_700 + rng.randint(0, 300), 1),
        (actors.colluder_a, 4_500 + rng.randint(0, 240), 1),
        (actors.colluder_b, 5_600 + rng.randint(0, 240), 1),
        (n2, 8_100 + rng.randint(0, 300), 1),
        (actors.colluder_a, 9_600 + rng.randint(0, 240), 1),
        (actors.colluder_b, 10_800 + rng.randint(0, 240), 1),
        (n2, 12_900 + rng.randint(0, 500), 1),
    ]
    return _realize_auction(
        seed=config.seed,
        item_key=item_key,
        seller_id=actors.seller_collusion,
        category_id=cat_id,
        category_name=cat_name,
        starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(1, 6) * 50_000,
        bid_increment=_BID_INCREMENT_VND,
        start_time=start_time,
        duration_seconds=_AUCTION_DURATION_SECONDS,
        split=split,
        scenario_tag="colluding_pair",
        bid_plan=plan,
        actor_labels=actor_labels,
    )


def _simulate_adaptive_shill_auction(
    *,
    config: FraudSimulationConfig,
    rng: Random,
    actors: _ActorRegistry,
    item_key: str,
    seller_id: str,
    start_time: datetime,
    split: SplitName,
    category_idx: int,
    adaptive_wins: bool,
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    cat_id, cat_name = actors.categories[category_idx]
    n1, n2, n3 = _pick_normals(rng, actors.normal_bidders, 3)
    if adaptive_wins:
        # Cheap general-seller auction won intentionally by adaptive shill to lift winning_ratio.
        plan = [
            (n1, 2_400 + rng.randint(0, 300), 1),
            (n2, 5_000 + rng.randint(0, 300), 1),
            (actors.adaptive_shill, 12_200 + rng.randint(0, 400), 1),
        ]
    else:
        # Stealthy bid after 25% elapsed (>3600s) and low share (2 of 6 bids) to evade static rules.
        plan = [
            (n1, 1_500 + rng.randint(0, 300), 1),
            (n2, 3_900 + rng.randint(0, 300), 1),
            (actors.adaptive_shill, 5_400 + rng.randint(0, 300), 1),
            (n3, 7_800 + rng.randint(0, 300), 1),
            (actors.adaptive_shill, 9_600 + rng.randint(0, 300), 1),
            (n1, 11_700 + rng.randint(0, 500), 1),
        ]
    extra_price = 0 if adaptive_wins else rng.randrange(2, 6) * 50_000
    return _realize_auction(
        seed=config.seed,
        item_key=item_key,
        seller_id=seller_id,
        category_id=cat_id,
        category_name=cat_name,
        starting_price=_MIN_STARTING_PRICE_VND + extra_price,
        bid_increment=_BID_INCREMENT_VND,
        start_time=start_time,
        duration_seconds=_AUCTION_DURATION_SECONDS,
        split=split,
        scenario_tag="adaptive_shill",
        bid_plan=plan,
        actor_labels=actor_labels,
    )


def _simulate_suspicious_legit_auction(
    *,
    config: FraudSimulationConfig,
    rng: Random,
    actors: _ActorRegistry,
    item_key: str,
    start_time: datetime,
    split: SplitName,
    category_idx: int,
    collector_wins: bool,
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    cat_id, cat_name = actors.categories[category_idx]
    n1, n2 = _pick_normals(rng, actors.normal_bidders, 2)
    # Loyal collector looks suspicious (high seller concentration + high bid share), yet is legit.
    plan = [
        (actors.suspicious_legit, 400 + rng.randint(0, 180), 1),
        (n1, 2_100 + rng.randint(0, 300), 1),
        (actors.suspicious_legit, 4_200 + rng.randint(0, 300), 1),
        (n2, 6_300 + rng.randint(0, 300), 1),
        (actors.suspicious_legit, 8_400 + rng.randint(0, 300), 1),
        (n1, 10_200 + rng.randint(0, 300), 1),
        (actors.suspicious_legit, 12_000 + rng.randint(0, 300), 1),
    ]
    if not collector_wins:
        plan.append((n2, 13_200 + rng.randint(0, 400), 1))
    return _realize_auction(
        seed=config.seed,
        item_key=item_key,
        seller_id=actors.seller_niche,
        category_id=cat_id,
        category_name=cat_name,
        starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(1, 5) * 50_000,
        bid_increment=_BID_INCREMENT_VND,
        start_time=start_time,
        duration_seconds=_AUCTION_DURATION_SECONDS,
        split=split,
        scenario_tag="suspicious_legit",
        bid_plan=plan,
        actor_labels=actor_labels,
    )


def _simulate_normal_auction(
    *,
    config: FraudSimulationConfig,
    rng: Random,
    actors: _ActorRegistry,
    item_key: str,
    seller_id: str,
    start_time: datetime,
    split: SplitName,
    category_idx: int,
    extra_bidders: Sequence[str] = (),
    actor_labels: Mapping[str, tuple[int, FraudScenario, str, str | None]],
) -> tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]:
    cat_id, cat_name = actors.categories[category_idx]
    pool = [b for b in actors.normal_bidders if b not in extra_bidders]
    chosen = rng.sample(pool, k=3)
    b1, b2, b3 = chosen
    participants = [*extra_bidders, b1, b2, b3]
    plan: list[tuple[str, int, int]] = []
    current_offset = 900
    last_bidder: str | None = None
    for step in range(4 + len(extra_bidders)):
        candidates = [b for b in participants if b != last_bidder]
        bidder = candidates[step % len(candidates)]
        if step == 0 and extra_bidders:
            bidder = extra_bidders[0]
        current_offset += 1_200 + rng.randint(60, 480)
        plan.append((bidder, current_offset, 1))
        last_bidder = bidder
    return _realize_auction(
        seed=config.seed,
        item_key=item_key,
        seller_id=seller_id,
        category_id=cat_id,
        category_name=cat_name,
        starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 6) * 50_000,
        bid_increment=_BID_INCREMENT_VND,
        start_time=start_time,
        duration_seconds=_AUCTION_DURATION_SECONDS,
        split=split,
        scenario_tag="normal_legit",
        bid_plan=plan,
        actor_labels=actor_labels,
    )


def simulate_fraud_dataset(
    config: FraudSimulationConfig = DEFAULT_FRAUD_SIM_CONFIG,
    *,
    git_commit: str | None = None,
) -> SimulatedFraudDataset:
    """Generate a reproducible synthetic fraud dataset spanning history and evaluation splits."""
    rng = Random(config.seed)
    actors = _build_actors(config.seed)
    start_at = config.start_at.astimezone(UTC)
    eval_start_at = start_at + timedelta(days=config.history_days)
    total_days = config.history_days + config.eval_days

    actor_labels: dict[str, tuple[int, FraudScenario, str, str | None]] = {
        actors.solo_shill: (1, "solo_shill", "solo_shill", None),
        actors.colluder_a: (1, "colluding_pair", "colluding_pair", actors.collusion_group_id),
        actors.colluder_b: (1, "colluding_pair", "colluding_pair", actors.collusion_group_id),
        actors.adaptive_shill: (1, "adaptive_shill", "adaptive_shill", None),
        actors.suspicious_legit: (0, "suspicious_legit", "loyal_collector", None),
    }

    auctions: list[SimulatedAuction] = []
    bids: list[SimulatedBid] = []
    labels: list[SimulatedLabel] = []

    def _record(item: tuple[SimulatedAuction, list[SimulatedBid], list[SimulatedLabel]]) -> None:
        auc, auc_bids, auc_labels = item
        auctions.append(auc)
        bids.extend(auc_bids)
        labels.extend(auc_labels)

    for day in range(total_days):
        split: SplitName = "history" if day < config.history_days else "evaluation"
        day_base = start_at + timedelta(days=day)
        day_tag = f"{split}-d{day}"

        # 1. Solo shill auction (same seller_solo every day; bidder_tendency >= 0.80, wins=0).
        _record(
            _simulate_solo_shill_auction(
                config=config,
                rng=rng,
                actors=actors,
                item_key=f"{day_tag}/solo",
                start_time=day_base + timedelta(hours=1),
                split=split,
                category_idx=day % len(actors.categories),
                actor_labels=actor_labels,
            )
        )

        # 2. Colluding pair auction (same seller_collusion every day; alternating bids).
        _record(
            _simulate_colluding_pair_auction(
                config=config,
                rng=rng,
                actors=actors,
                item_key=f"{day_tag}/collusion",
                start_time=day_base + timedelta(hours=5),
                split=split,
                category_idx=(day + 1) % len(actors.categories),
                actor_labels=actor_labels,
            )
        )

        # 3. Adaptive shill: ~60% with seller_adaptive (loss), ~40% general (with some wins).
        if day % 5 in {0, 1, 2}:
            _record(
                _simulate_adaptive_shill_auction(
                    config=config,
                    rng=rng,
                    actors=actors,
                    item_key=f"{day_tag}/adaptive",
                    seller_id=actors.seller_adaptive,
                    start_time=day_base + timedelta(hours=9),
                    split=split,
                    category_idx=(day + 2) % len(actors.categories),
                    adaptive_wins=False,
                    actor_labels=actor_labels,
                )
            )
        else:
            general_seller = actors.general_sellers[day % len(actors.general_sellers)]
            _record(
                _simulate_adaptive_shill_auction(
                    config=config,
                    rng=rng,
                    actors=actors,
                    item_key=f"{day_tag}/adaptive-spread",
                    seller_id=general_seller,
                    start_time=day_base + timedelta(hours=9),
                    split=split,
                    category_idx=(day + 2) % len(actors.categories),
                    adaptive_wins=(day % 5 == 3),
                    actor_labels=actor_labels,
                )
            )

        # 4. Suspicious legit hard-negative collector (loyal to seller_niche, ~50% wins).
        _record(
            _simulate_suspicious_legit_auction(
                config=config,
                rng=rng,
                actors=actors,
                item_key=f"{day_tag}/suspicious-legit",
                start_time=day_base + timedelta(hours=13),
                split=split,
                category_idx=day % len(actors.categories),
                collector_wins=(day % 2 == 0),
                actor_labels=actor_labels,
            )
        )

        # 5. Normal background auctions across all 3 categories for F12 category peer baselines.
        for cat_idx in range(len(actors.categories)):
            seller_id = actors.general_sellers[(day + cat_idx) % len(actors.general_sellers)]
            extra: tuple[str, ...] = ()
            if day == 0 and cat_idx == 0:
                extra = (actors.solo_shill,)
            elif day == 0 and cat_idx == 1:
                extra = (actors.colluder_a,)
            elif day == 0 and cat_idx == 2:
                extra = (actors.colluder_b,)
            _record(
                _simulate_normal_auction(
                    config=config,
                    rng=rng,
                    actors=actors,
                    item_key=f"{day_tag}/normal-{cat_idx}",
                    seller_id=seller_id,
                    start_time=day_base + timedelta(hours=17 + cat_idx),
                    split=split,
                    category_idx=cat_idx,
                    extra_bidders=extra,
                    actor_labels=actor_labels,
                )
            )

    bids.sort(key=lambda item: (item.bid_time, item.auction_id, item.event_version, item.event_id))

    scenario_counts: dict[str, int] = defaultdict(int)
    eval_class_counts: dict[str, int] = {"0": 0, "1": 0}
    label_counts_by_split: dict[str, int] = defaultdict(int)
    auction_counts_by_split: dict[str, int] = defaultdict(int)

    for auc in auctions:
        auction_counts_by_split[auc.split] += 1
    for lbl in labels:
        label_counts_by_split[lbl.split] += 1
        if lbl.split == "evaluation":
            scenario_counts[lbl.scenario] += 1
            eval_class_counts[str(lbl.is_shill)] += 1

    resolved_commit = git_commit if git_commit is not None else _detect_git_commit()
    manifest: dict[str, object] = {
        "schemaVersion": 1,
        "synthetic": True,
        "dataOrigin": "f14_fraud_simulator",
        "isolationNote": (
            "Synthetic simulation fixtures only; strictly separated from real UCI training data."
        ),
        "seed": config.seed,
        "gitCommit": resolved_commit,
        "startAt": format_utc(start_at),
        "historyStartAt": format_utc(start_at),
        "evalStartAt": format_utc(eval_start_at),
        "historyDays": config.history_days,
        "evalDays": config.eval_days,
        "auctionCounts": dict(auction_counts_by_split),
        "bidCount": len(bids),
        "labelCountsBySplit": dict(label_counts_by_split),
        "evaluationScenarioCounts": dict(sorted(scenario_counts.items())),
        "evaluationClassCounts": eval_class_counts,
        "actors": {
            "soloShill": actors.solo_shill,
            "colludingPair": [actors.colluder_a, actors.colluder_b],
            "collusionGroupId": actors.collusion_group_id,
            "adaptiveShill": actors.adaptive_shill,
            "suspiciousLegit": actors.suspicious_legit,
            "sellers": {
                "solo": actors.seller_solo,
                "collusion": actors.seller_collusion,
                "adaptive": actors.seller_adaptive,
                "niche": actors.seller_niche,
            },
        },
    }

    return SimulatedFraudDataset(
        config=config,
        history_start_at=start_at,
        eval_start_at=eval_start_at,
        auctions=tuple(auctions),
        bids=tuple(bids),
        labels=tuple(labels),
        manifest=manifest,
    )


def _write_csv(path: Path, fields: tuple[str, ...], rows: Iterable[Mapping[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def generate_fraud_dataset(
    config: FraudSimulationConfig,
    output_dir: Path,
    *,
    git_commit: str | None = None,
) -> SimulatedFraudDataset:
    """Write reproducible fraud simulation auctions, bids, labels, and manifest to an empty dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise ValueError("output directory must be empty")

    dataset = simulate_fraud_dataset(config, git_commit=git_commit)
    _write_csv(
        output_dir / "auctions.csv",
        AUCTION_FIELDS,
        (auc.to_csv_row() for auc in dataset.auctions),
    )
    _write_csv(
        output_dir / "bids.csv",
        BID_FIELDS,
        (bid.to_csv_row() for bid in dataset.bids),
    )
    _write_csv(
        output_dir / "labels.csv",
        LABEL_FIELDS,
        (lbl.to_csv_row() for lbl in dataset.labels),
    )
    (output_dir / "manifest.json").write_text(
        json.dumps(dataset.manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return dataset


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = FraudSimulationConfig()
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=defaults.seed)
    parser.add_argument("--history-days", type=int, default=defaults.history_days)
    parser.add_argument("--eval-days", type=int, default=defaults.eval_days)
    parser.add_argument("--start-at", type=datetime.fromisoformat, default=defaults.start_at)
    parser.add_argument("--git-commit", type=str, default=None)
    args = parser.parse_args(argv)
    try:
        config = FraudSimulationConfig(
            seed=args.seed,
            history_days=args.history_days,
            eval_days=args.eval_days,
            start_at=args.start_at,
        )
        dataset = generate_fraud_dataset(config, args.output_dir, git_commit=args.git_commit)
    except (ValueError, OSError) as error:
        parser.error(str(error))

    print(
        f"Fraud simulation complete: seed={config.seed} auctions={len(dataset.auctions)} "
        f"bids={len(dataset.bids)} labels={len(dataset.labels)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
