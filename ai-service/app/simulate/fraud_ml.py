"""Deterministic multi-scenario simulator for runtime ML fraud training & evaluation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from random import Random

from app.fraud.features import (
    BidRecord,
    FeatureVectorResult,
    HistoricalAuctionRecord,
    extract_ml_runtime_features,
    extract_runtime_features,
)
from app.simulate.fraud import (
    _BID_INCREMENT_VND,
    _CATEGORIES,
    _MIN_STARTING_PRICE_VND,
    SimulatedAuction,
    SimulatedBid,
    _realize_auction,
    stable_id,
)

RuntimeSplit = str  # "warmup" | "train" | "val" | "test_seen" | "test_unseen"
_DURATIONS_HOURS = (2, 4, 6, 12, 24)


@dataclass(frozen=True)
class SimulatedMLRow:
    auction_id: str
    bidder_id: str
    split: RuntimeSplit
    scenario: str
    is_shill: int
    ml_features: dict[str, float]
    rules_features_result: FeatureVectorResult


@dataclass(frozen=True)
class _MLActors:
    categories: tuple[tuple[str, str], ...]
    seller_solo_a: str
    seller_solo_b: str
    seller_adaptive: str
    seller_niche: str
    seller_unseen_a: str
    seller_unseen_b: str
    general_sellers: tuple[str, ...]
    solo_classic: str
    solo_late_stop: str
    solo_multi_seller: str
    adaptive_shill: str
    unseen_stealth_shill: str
    loyal_buyer: str
    frequent_winner: str
    newcomers: tuple[str, ...]
    normal_bidders: tuple[str, ...]


def _build_ml_actors(seed: int) -> _MLActors:
    categories = tuple((stable_id(seed, "ml-cat", slug), name) for slug, name in _CATEGORIES)
    return _MLActors(
        categories=categories,
        seller_solo_a=stable_id(seed, "ml-seller", "solo-a"),
        seller_solo_b=stable_id(seed, "ml-seller", "solo-b"),
        seller_adaptive=stable_id(seed, "ml-seller", "adaptive"),
        seller_niche=stable_id(seed, "ml-seller", "niche"),
        seller_unseen_a=stable_id(seed, "ml-seller", "unseen-a"),
        seller_unseen_b=stable_id(seed, "ml-seller", "unseen-b"),
        general_sellers=tuple(stable_id(seed, "ml-seller", f"gen-{i}") for i in range(6)),
        solo_classic=stable_id(seed, "ml-bidder", "solo-classic"),
        solo_late_stop=stable_id(seed, "ml-bidder", "solo-late-stop"),
        solo_multi_seller=stable_id(seed, "ml-bidder", "solo-multi"),
        adaptive_shill=stable_id(seed, "ml-bidder", "adaptive-shill"),
        unseen_stealth_shill=stable_id(seed, "ml-bidder", "unseen-stealth"),
        loyal_buyer=stable_id(seed, "ml-bidder", "loyal-buyer"),
        frequent_winner=stable_id(seed, "ml-bidder", "freq-winner"),
        newcomers=tuple(stable_id(seed, "ml-bidder", f"newcomer-{i}") for i in range(40)),
        normal_bidders=tuple(stable_id(seed, "ml-bidder", f"normal-{i}") for i in range(25)),
    )


def _make_plan(
    rng: Random,
    *,
    duration_seconds: int,
    sequence: list[tuple[str, float]],
) -> list[tuple[str, int, int]]:
    """Convert (bidder_id, progress_ratio) into strictly monotonic bid_plan."""
    plan: list[tuple[str, int, int]] = []
    last_offset = -1
    for bidder_id, ratio in sequence:
        jitter = rng.randint(-60, 60)
        offset = int(round(ratio * duration_seconds)) + jitter
        offset = max(last_offset + 1, min(duration_seconds - 10, offset))
        if offset >= duration_seconds:
            offset = duration_seconds - 1
        if offset <= last_offset:
            offset = last_offset + 1
        if offset >= duration_seconds:
            break
        plan.append((bidder_id, offset, rng.choice((1, 1, 1, 2))))
        last_offset = offset
    return plan


def generate_ml_runtime_dataset(
    *,
    seed: int = 42,
    warmup_per_category: int = 35,
    main_days: int = 60,
    unseen_days: int = 18,
) -> tuple[list[SimulatedMLRow], dict[str, object]]:
    """Generate auctions, extract canonical ML & rules features, and split by auction_id."""
    rng = Random(seed)
    actors = _build_ml_actors(seed)
    start_at = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

    auctions: list[SimulatedAuction] = []
    bids: list[SimulatedBid] = []
    auction_split_map: dict[str, RuntimeSplit] = {}
    row_scenario_map: dict[tuple[str, str], tuple[int, str]] = {}

    def _add_auction(
        *,
        item_key: str,
        seller_id: str,
        cat_idx: int,
        auc_start: datetime,
        duration_hours: int,
        starting_price: int,
        sequence: list[tuple[str, float]],
        split_tag: RuntimeSplit,
        shill_bidders: dict[str, str],
        legit_tag_overrides: dict[str, str] | None = None,
    ) -> None:
        cat_id, cat_name = actors.categories[cat_idx]
        duration_seconds = duration_hours * 3600
        plan = _make_plan(rng, duration_seconds=duration_seconds, sequence=sequence)
        if not plan:
            return
        actor_labels: dict[str, tuple[int, str, str, str | None]] = {}
        for bidder_id, _ in sequence:
            if bidder_id in shill_bidders:
                scen = shill_bidders[bidder_id]
                actor_labels[bidder_id] = (1, "solo_shill", scen, None)
            elif legit_tag_overrides and bidder_id in legit_tag_overrides:
                actor_labels[bidder_id] = (0, "normal_legit", legit_tag_overrides[bidder_id], None)
            else:
                actor_labels[bidder_id] = (0, "normal_legit", "normal_legit", None)

        auc, auc_bids, _ = _realize_auction(
            seed=seed,
            item_key=item_key,
            seller_id=seller_id,
            category_id=cat_id,
            category_name=cat_name,
            starting_price=starting_price,
            bid_increment=_BID_INCREMENT_VND,
            start_time=auc_start,
            duration_seconds=duration_seconds,
            split="history" if split_tag in {"warmup", "train", "val"} else "evaluation",
            scenario_tag="normal_legit",
            bid_plan=plan,
            actor_labels=actor_labels,  # type: ignore[arg-type]
        )
        auctions.append(auc)
        bids.extend(auc_bids)
        auction_split_map[auc.auction_id] = split_tag
        for b in auc_bids:
            if b.bidder_id in shill_bidders:
                row_scenario_map[(auc.auction_id, b.bidder_id)] = (1, shill_bidders[b.bidder_id])
            elif legit_tag_overrides and b.bidder_id in legit_tag_overrides:
                row_scenario_map[(auc.auction_id, b.bidder_id)] = (
                    0,
                    legit_tag_overrides[b.bidder_id],
                )
            else:
                row_scenario_map[(auc.auction_id, b.bidder_id)] = (0, "normal_legit")

    # 1. Warmup: >= 35 normal auctions per category so category peer baseline is well-populated.
    for idx in range(warmup_per_category):
        for cat_idx in range(len(actors.categories)):
            n1, n2, n3, n4 = rng.sample(list(actors.normal_bidders), 4)
            auc_start = start_at + timedelta(hours=idx * 6 + cat_idx)
            _add_auction(
                item_key=f"warmup-{idx}-{cat_idx}",
                seller_id=actors.general_sellers[(idx + cat_idx) % len(actors.general_sellers)],
                cat_idx=cat_idx,
                auc_start=auc_start,
                duration_hours=4,
                starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 8) * 100_000,
                sequence=[
                    (n1, 0.12),
                    (n2, 0.28),
                    (n3, 0.45),
                    (n1, 0.62),
                    (n4, 0.78),
                    (n2, 0.91),
                ],
                split_tag="warmup",
                shill_bidders={},
            )

    main_start = start_at + timedelta(hours=warmup_per_category * 6 + 48)

    # 2. Main pool (train / val / test_seen grouped by auction_id).
    for day in range(main_days):
        day_time = main_start + timedelta(days=day)
        dur = rng.choice(_DURATIONS_HOURS)

        # Group-level deterministic split: 60% train, 20% val, 20% test_seen
        mod = day % 5
        split_tag: RuntimeSplit = (
            "train" if mod in {0, 1, 2} else ("val" if mod == 3 else "test_seen")
        )

        # 2a. Solo shill classic
        n1, n2, n3 = rng.sample(list(actors.normal_bidders), 3)
        _add_auction(
            item_key=f"main-{day}-solo-classic",
            seller_id=actors.seller_solo_a,
            cat_idx=day % 3,
            auc_start=day_time + timedelta(hours=1),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 10) * 100_000,
            sequence=[
                (actors.solo_classic, 0.04),
                (n1, 0.16),
                (actors.solo_classic, 0.28),
                (n2, 0.42),
                (actors.solo_classic, 0.56),
                (n1, 0.69),
                (actors.solo_classic, 0.78),
                (n3, 0.93),
            ],
            split_tag=split_tag,
            shill_bidders={actors.solo_classic: "solo_shill_classic"},
        )

        # 2b. Solo shill late stop
        n1, n2, n3 = rng.sample(list(actors.normal_bidders), 3)
        _add_auction(
            item_key=f"main-{day}-solo-latestop",
            seller_id=actors.seller_solo_b,
            cat_idx=(day + 1) % 3,
            auc_start=day_time + timedelta(hours=3),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(1, 12) * 100_000,
            sequence=[
                (n1, 0.15),
                (actors.solo_late_stop, 0.30),
                (n2, 0.42),
                (actors.solo_late_stop, 0.52),
                (n1, 0.63),
                (actors.solo_late_stop, 0.74),
                (n3, 0.89),
                (n2, 0.96),
            ],
            split_tag=split_tag,
            shill_bidders={actors.solo_late_stop: "solo_shill_late_stop"},
        )

        # 2c. Solo shill multi-seller
        n1, n2 = rng.sample(list(actors.normal_bidders), 2)
        seller_m = actors.seller_solo_a if day % 2 == 0 else actors.seller_solo_b
        _add_auction(
            item_key=f"main-{day}-solo-multi",
            seller_id=seller_m,
            cat_idx=(day + 2) % 3,
            auc_start=day_time + timedelta(hours=5),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 8) * 150_000,
            sequence=[
                (actors.solo_multi_seller, 0.07),
                (n1, 0.22),
                (actors.solo_multi_seller, 0.38),
                (n2, 0.55),
                (actors.solo_multi_seller, 0.70),
                (n1, 0.90),
            ],
            split_tag=split_tag,
            shill_bidders={actors.solo_multi_seller: "solo_shill_multi_seller"},
        )

        # 2d. Adaptive shill (low bid share, spread across sellers, occasional win)
        n1, n2, n3 = rng.sample(list(actors.normal_bidders), 3)
        adaptive_seller = (
            actors.seller_adaptive
            if day % 3 != 0
            else actors.general_sellers[day % len(actors.general_sellers)]
        )
        adaptive_wins = day % 6 == 0
        seq_adaptive = (
            [(n1, 0.20), (n2, 0.45), (actors.adaptive_shill, 0.88)]
            if adaptive_wins
            else [
                (n1, 0.14),
                (n2, 0.30),
                (actors.adaptive_shill, 0.44),
                (n3, 0.60),
                (actors.adaptive_shill, 0.73),
                (n1, 0.92),
            ]
        )
        _add_auction(
            item_key=f"main-{day}-adaptive",
            seller_id=adaptive_seller,
            cat_idx=day % 3,
            auc_start=day_time + timedelta(hours=7),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND
            + (0 if adaptive_wins else rng.randrange(2, 10) * 100_000),
            sequence=seq_adaptive,
            split_tag=split_tag,
            shill_bidders={actors.adaptive_shill: "adaptive_shill"},
        )

        # 2e. Legitimate: busy auction
        bidders_busy = rng.sample(list(actors.normal_bidders), 6)
        seq_busy = [(bidders_busy[i % 6], 0.05 + i * 0.065) for i in range(14)]
        _add_auction(
            item_key=f"main-{day}-busy",
            seller_id=actors.general_sellers[day % len(actors.general_sellers)],
            cat_idx=(day + 1) % 3,
            auc_start=day_time + timedelta(hours=9),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 6) * 200_000,
            sequence=seq_busy,
            split_tag=split_tag,
            shill_bidders={},
            legit_tag_overrides={b: "busy_auction_legit" for b in bidders_busy},
        )

        # 2f. Legitimate: sniping + newcomer + loyal_buyer + frequent_winner
        newcomer = actors.newcomers[day % len(actors.newcomers)]
        n1, n2 = rng.sample(list(actors.normal_bidders), 2)
        _add_auction(
            item_key=f"main-{day}-legit-mix",
            seller_id=(
                actors.seller_niche
                if day % 2 == 0
                else actors.general_sellers[(day + 1) % len(actors.general_sellers)]
            ),
            cat_idx=(day + 2) % 3,
            auc_start=day_time + timedelta(hours=11),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(1, 8) * 100_000,
            sequence=[
                (actors.loyal_buyer, 0.10),
                (n1, 0.30),
                (actors.loyal_buyer, 0.50),
                (newcomer, 0.72),
                (actors.frequent_winner, 0.87),
                (n2, 0.92),
                (actors.loyal_buyer if day % 2 == 0 else actors.frequent_winner, 0.96),
            ],
            split_tag=split_tag,
            shill_bidders={},
            legit_tag_overrides={
                actors.loyal_buyer: "loyal_buyer_legit",
                actors.frequent_winner: "frequent_winner_legit",
                newcomer: "newcomer_legit",
                n2: "sniping_legit",
            },
        )

        # 2g. Standard normal legit auctions across categories
        for cat_idx in range(3):
            n1, n2, n3 = rng.sample(list(actors.normal_bidders), 3)
            _add_auction(
                item_key=f"main-{day}-norm-{cat_idx}",
                seller_id=actors.general_sellers[(day + cat_idx) % len(actors.general_sellers)],
                cat_idx=cat_idx,
                auc_start=day_time + timedelta(hours=14 + cat_idx * 2),
                duration_hours=dur,
                starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 15) * 100_000,
                sequence=[
                    (n1, 0.08 + rng.random() * 0.15),
                    (n2, 0.30 + rng.random() * 0.15),
                    (n3, 0.55 + rng.random() * 0.15),
                    (n1, 0.78 + rng.random() * 0.10),
                    (n2, 0.92),
                ],
                split_tag=split_tag,
                shill_bidders={},
            )

    # 3. Held-out unseen scenario family: unseen_stealth_shill -> test_unseen ONLY.
    unseen_start = main_start + timedelta(days=main_days + 2)
    for day in range(unseen_days):
        day_time = unseen_start + timedelta(days=day)
        dur = rng.choice(_DURATIONS_HOURS)
        n1, n2, n3 = rng.sample(list(actors.normal_bidders), 3)
        seller_u = actors.seller_unseen_a if day % 2 == 0 else actors.seller_unseen_b
        _add_auction(
            item_key=f"unseen-{day}-stealth",
            seller_id=seller_u,
            cat_idx=day % 3,
            auc_start=day_time + timedelta(hours=2),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(2, 12) * 100_000,
            sequence=[
                (n1, 0.12),
                (actors.unseen_stealth_shill, 0.26),
                (n2, 0.41),
                (actors.unseen_stealth_shill, 0.55),
                (n3, 0.71),
                (actors.unseen_stealth_shill, 0.80),
                (n1, 0.93),
            ],
            split_tag="test_unseen",
            shill_bidders={actors.unseen_stealth_shill: "unseen_stealth_shill"},
        )
        # Normal auction in unseen window for realistic class balance
        _add_auction(
            item_key=f"unseen-{day}-norm",
            seller_id=actors.general_sellers[day % len(actors.general_sellers)],
            cat_idx=(day + 1) % 3,
            auc_start=day_time + timedelta(hours=6),
            duration_hours=dur,
            starting_price=_MIN_STARTING_PRICE_VND + rng.randrange(0, 10) * 100_000,
            sequence=[
                (n1, 0.10),
                (n2, 0.35),
                (n3, 0.60),
                (n1, 0.88),
            ],
            split_tag="test_unseen",
            shill_bidders={},
        )

    # Index bids & history for fast runtime feature extraction
    bids_by_auction: dict[str, list[BidRecord]] = defaultdict(list)
    participated_by_bidder: dict[str, list[HistoricalAuctionRecord]] = defaultdict(list)
    peers_by_category: dict[str, list[HistoricalAuctionRecord]] = defaultdict(list)

    bid_times_by_auction: dict[str, list[datetime]] = defaultdict(list)
    bidders_by_auction: dict[str, set[str]] = defaultdict(set)
    for b in bids:
        bids_by_auction[b.auction_id].append(b.to_bid_record())
        bid_times_by_auction[b.auction_id].append(b.bid_time)
        bidders_by_auction[b.auction_id].add(b.bidder_id)

    for auc in auctions:
        bt = tuple(sorted(bid_times_by_auction[auc.auction_id]))
        peers_by_category[auc.category_id].append(
            auc.to_historical_record(bidder_participated=False, bid_times=bt)
        )
        for bidder_id in bidders_by_auction[auc.auction_id]:
            participated_by_bidder[bidder_id].append(
                auc.to_historical_record(bidder_participated=True, bid_times=bt)
            )

    rows: list[SimulatedMLRow] = []
    for auc in auctions:
        split_tag = auction_split_map[auc.auction_id]
        if split_tag == "warmup":
            continue
        meta = auc.to_auction_metadata()
        auc_bids = bids_by_auction[auc.auction_id]
        cat_peers = peers_by_category[auc.category_id]
        for bidder_id in sorted(bidders_by_auction[auc.auction_id]):
            hist = participated_by_bidder[bidder_id]
            ml_res = extract_ml_runtime_features(
                auction=meta,
                bidder_id=bidder_id,
                stage="post_auction",
                as_of=auc.ended_at,
                bids=auc_bids,
                bidder_history=hist,
                history_is_complete=True,
                category_peer_auctions=cat_peers,
            )
            rules_res = extract_runtime_features(
                auction=meta,
                bidder_id=bidder_id,
                stage="post_auction",
                as_of=auc.ended_at,
                bids=auc_bids,
                bidder_history=hist,
                history_is_complete=True,
                category_peer_auctions=cat_peers,
            )
            is_shill, scenario = row_scenario_map[(auc.auction_id, bidder_id)]
            rows.append(
                SimulatedMLRow(
                    auction_id=auc.auction_id,
                    bidder_id=bidder_id,
                    split=split_tag,
                    scenario=scenario,
                    is_shill=is_shill,
                    ml_features={k: float(v) for k, v in ml_res.features.items() if v is not None},
                    rules_features_result=rules_res,
                )
            )

    summary: dict[str, object] = {
        "seed": seed,
        "total_auctions": len(auctions),
        "scored_rows": len(rows),
    }
    return rows, summary
