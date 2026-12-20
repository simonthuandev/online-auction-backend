"""R14 candidate eligibility and five-signal hybrid ranking.

The caller supplies the authenticated user's UUID. Scores are internal to R14;
R16 owns the public recommendation response and R15 owns fallback/cache.
"""

import asyncio
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.projections.models import AuctionProjection, BidProjection
from app.projections.rest_client import AuctionRestClient, SourceRestError
from app.recommend.content import ProductVector
from app.recommend.interactions import decayed_weight


@dataclass(frozen=True)
class Candidate:
    auction_id: UUID
    product_id: UUID
    seller_id: UUID | None
    category_id: UUID | None
    status: str
    start_time: datetime | None
    end_time: datetime | None
    price: Decimal | None


@dataclass(frozen=True)
class Signal:
    user_id: UUID
    auction_id: UUID
    kind: str
    occurred_at: datetime


@dataclass(frozen=True)
class ProfileSignal:
    category_id: UUID
    score: float
    price_mean: float | None


@dataclass(frozen=True)
class Weights:
    content: float = 0.35
    collaborative: float = 0.25
    popularity: float = 0.15
    urgency: float = 0.15
    price: float = 0.10

    def __post_init__(self) -> None:
        values = (self.content, self.collaborative, self.popularity, self.urgency, self.price)
        if any(not math.isfinite(value) or value < 0 for value in values):
            raise ValueError("weights must be finite and nonnegative")
        if not math.isclose(math.fsum(values), 1.0, abs_tol=1e-9):
            raise ValueError("weights must sum to one")


DEFAULT_WEIGHTS = Weights()


@dataclass(frozen=True)
class RankedAuction:
    auction_id: UUID
    score: float
    content: float
    collaborative: float
    popularity: float
    urgency: float
    price: float


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def eligible(candidate: Candidate, user_id: UUID, now: datetime, bid_ids: set[UUID]) -> bool:
    """Fail closed when seller or required schedule fields are unknown."""
    if candidate.seller_id is None or candidate.seller_id == user_id:
        return False
    if candidate.auction_id in bid_ids:
        return False
    if candidate.status == "ACTIVE":
        return candidate.end_time is not None and _utc(candidate.end_time) > now
    if candidate.status == "PENDING":
        return candidate.start_time is not None and now < _utc(
            candidate.start_time
        ) <= now + timedelta(hours=24)
    return False


def _cosine(left: Mapping[str, float], right: Mapping[str, float]) -> float:
    if not left or not right:
        return 0.0
    smaller, larger = sorted((left, right), key=len)
    dot = math.fsum(value * larger.get(term, 0.0) for term, value in smaller.items())
    norm_left = math.sqrt(math.fsum(value * value for value in left.values()))
    norm_right = math.sqrt(math.fsum(value * value for value in right.values()))
    return min(1.0, max(0.0, dot / (norm_left * norm_right))) if norm_left and norm_right else 0.0


def _normalize(values: Mapping[UUID, float]) -> dict[UUID, float]:
    maximum = max(values.values(), default=0.0)
    return {key: max(0.0, value) / maximum if maximum > 0 else 0.0 for key, value in values.items()}


def profiles_at(
    user_id: UUID, history: Mapping[UUID, Candidate], signals: Iterable[Signal], now: datetime
) -> list[ProfileSignal]:
    """Recompute R13's category and price signals without writing a stale profile snapshot."""
    totals: dict[UUID, tuple[float, float, float]] = {}
    for event in signals:
        if event.user_id != user_id or _utc(event.occurred_at) > now:
            continue
        item = history.get(event.auction_id)
        if item is None or item.category_id is None:
            continue
        score, price_sum, price_weight = totals.get(item.category_id, (0.0, 0.0, 0.0))
        weight = decayed_weight(event.kind, _utc(event.occurred_at), now)
        totals[item.category_id] = (
            score + weight,
            price_sum + (float(item.price) * weight if item.price is not None else 0.0),
            price_weight + (weight if item.price is not None else 0.0),
        )
    return [
        ProfileSignal(category, score, price_sum / price_weight if price_weight else None)
        for category, (score, price_sum, price_weight) in totals.items()
    ]


def rank_auctions(
    user_id: UUID,
    candidates: Iterable[Candidate],
    history: Mapping[UUID, Candidate],
    signals: Iterable[Signal],
    vectors: Mapping[UUID, ProductVector],
    profiles: Iterable[ProfileSignal],
    *,
    now: datetime,
    confirmed_bid_ids: set[UUID],
    weights: Weights = DEFAULT_WEIGHTS,
    limit: int = 10,
) -> list[RankedAuction]:
    """Rank only candidates whose seller and bid status have been confirmed."""
    if limit < 0:
        raise ValueError("limit must be nonnegative")
    now = _utc(now)
    events = [event for event in signals if _utc(event.occurred_at) <= now]
    local_bids = {
        event.auction_id for event in events if event.user_id == user_id and event.kind == "bid"
    }
    excluded = confirmed_bid_ids | local_bids
    unique = {item.auction_id: item for item in candidates}
    valid = {
        auction_id: item
        for auction_id, item in unique.items()
        if eligible(item, user_id, now, excluded)
    }
    if not valid or limit == 0:
        return []

    user_items: dict[UUID, dict[UUID, float]] = defaultdict(lambda: defaultdict(float))
    popularity: dict[UUID, float] = defaultdict(float)
    for event in events:
        weight = decayed_weight(event.kind, _utc(event.occurred_at), now)
        user_items[event.user_id][event.auction_id] += weight
        popularity[event.auction_id] += weight

    # Content: a weighted centroid of products the user interacted with.
    preference: dict[str, float] = defaultdict(float)
    for auction_id, strength in user_items.get(user_id, {}).items():
        item = history.get(auction_id)
        if item is None:
            continue
        for term, value in vectors.get(item.product_id, {}).items():
            preference[term] += strength * value
    content = {
        auction_id: _cosine(preference, vectors.get(item.product_id, {}))
        for auction_id, item in valid.items()
    }

    # Basic user-based CF: similar users' weighted interactions with each candidate.
    target = {str(key): value for key, value in user_items.get(user_id, {}).items()}
    neighbors = {
        other: _cosine(target, {str(key): value for key, value in items.items()})
        for other, items in user_items.items()
        if other != user_id
    }
    collaborative_raw = {
        auction_id: math.fsum(
            similarity * items.get(auction_id, 0.0)
            for other, similarity in neighbors.items()
            if similarity > 0
            for items in (user_items[other],)
        )
        for auction_id in valid
    }
    collaborative = _normalize(collaborative_raw)
    popular = _normalize({key: popularity.get(key, 0.0) for key in valid})

    urgency: dict[UUID, float] = {}
    for auction_id, item in valid.items():
        if item.status == "ACTIVE" and item.end_time is not None:
            hours = (_utc(item.end_time) - now).total_seconds() / 3600
            urgency[auction_id] = max(0.0, 1.0 - hours / 24)
        elif item.start_time is not None:
            hours = (_utc(item.start_time) - now).total_seconds() / 3600
            urgency[auction_id] = 0.5 * max(0.0, 1.0 - hours / 24)

    profile_rows = list(profiles)
    profile_by_category = {row.category_id: row for row in profile_rows}
    total_profile = math.fsum(max(0.0, row.score) for row in profile_rows)
    overall_price_weight = math.fsum(
        row.score for row in profile_rows if row.price_mean is not None and row.score > 0
    )
    overall_price = (
        math.fsum(
            row.score * row.price_mean
            for row in profile_rows
            if row.price_mean is not None and row.score > 0
        )
        / overall_price_weight
        if overall_price_weight
        else None
    )
    price_fit: dict[UUID, float] = {}
    for auction_id, item in valid.items():
        row = profile_by_category.get(item.category_id) if item.category_id else None
        reference = row.price_mean if row and row.price_mean is not None else overall_price
        if item.price is None or reference is None or reference <= 0:
            price_fit[auction_id] = 0.0
        else:
            amount = float(item.price)
            price_fit[auction_id] = math.exp(-abs(math.log((amount + 1) / (reference + 1))))

    result: list[RankedAuction] = []
    for auction_id, item in valid.items():
        category_preference = (
            max(0.0, profile_by_category[item.category_id].score) / total_profile
            if total_profile and item.category_id in profile_by_category
            else 0.0
        )
        content_score = 0.8 * content[auction_id] + 0.2 * category_preference
        score = math.fsum(
            (
                weights.content * content_score,
                weights.collaborative * collaborative[auction_id],
                weights.popularity * popular[auction_id],
                weights.urgency * urgency[auction_id],
                weights.price * price_fit[auction_id],
            )
        )
        result.append(
            RankedAuction(
                auction_id,
                score,
                content_score,
                collaborative[auction_id],
                popular[auction_id],
                urgency[auction_id],
                price_fit[auction_id],
            )
        )
    return sorted(result, key=lambda row: (-row.score, row.auction_id))[:limit]


async def _confirm_no_bid(client: AuctionRestClient, auction_id: UUID, user_id: UUID) -> bool:
    page = 1
    seen: set[UUID] = set()
    expected_total = None
    correlation_id = uuid4()
    try:
        while True:
            response = await client.list_bids(
                auction_id=auction_id, page=page, page_size=100, correlation_id=correlation_id
            )
            items, total = response.get("items"), response.get("total")
            if (
                not isinstance(items, list)
                or type(total) is not int
                or total < 0
                or response.get("page") != page
                or response.get("pageSize") != 100
                or (expected_total is not None and total != expected_total)
                or len(items) != min(100, max(0, total - (page - 1) * 100))
            ):
                return False
            expected_total = total
            for bid in items:
                if not isinstance(bid, dict):
                    return False
                bid_id = UUID(bid["id"])
                bidder = UUID(bid["bidderId"])
                if UUID(bid["auctionId"]) != auction_id or bid_id in seen or bidder == user_id:
                    return False
                seen.add(bid_id)
            if len(seen) == total:
                return True
            page += 1
    except (SourceRestError, ValueError, TypeError, KeyError, AttributeError):
        return False


async def load_confirmed_candidates(
    session: AsyncSession,
    user_id: UUID,
    now: datetime,
    auction_client: AuctionRestClient,
    *,
    concurrency: int = 8,
) -> list[Candidate]:
    """Cross-check bid history in bounded concurrent batches; discard uncertainty."""
    if concurrency < 1:
        raise ValueError("concurrency must be positive")
    now = _utc(now)
    projection_rows = (await session.execute(select(AuctionProjection))).scalars().all()
    local_bids = set(
        (
            await session.execute(
                select(BidProjection.auction_id).where(BidProjection.bidder_id == user_id)
            )
        )
        .scalars()
        .all()
    )
    candidates = []
    for row in projection_rows:
        item = Candidate(
            row.auction_id,
            row.product_id,
            row.seller_id,
            row.category_id,
            row.status,
            row.start_time,
            row.end_time,
            row.current_price if row.current_price is not None else row.starting_price,
        )
        if eligible(item, user_id, now, local_bids):
            candidates.append(item)
    confirmed: list[Candidate] = []
    for start in range(0, len(candidates), concurrency):
        batch = candidates[start : start + concurrency]
        checks = await asyncio.gather(
            *(_confirm_no_bid(auction_client, item.auction_id, user_id) for item in batch)
        )
        confirmed.extend(item for item, ok in zip(batch, checks, strict=True) if ok)
    return confirmed


async def rank_from_db(
    session: AsyncSession,
    user_id: UUID,
    auction_client: AuctionRestClient,
    *,
    now: datetime,
    weights: Weights = DEFAULT_WEIGHTS,
    limit: int = 10,
) -> list[RankedAuction]:
    """Load only ai_db state and verified Auction bid history for R16."""
    candidates = await load_confirmed_candidates(session, user_id, now, auction_client)
    if not candidates:
        return []
    auctions = (await session.execute(select(AuctionProjection))).scalars().all()
    history = {
        row.auction_id: Candidate(
            row.auction_id,
            row.product_id,
            row.seller_id,
            row.category_id,
            row.status,
            row.start_time,
            row.end_time,
            row.current_price if row.current_price is not None else row.starting_price,
        )
        for row in auctions
    }
    interaction_rows = (
        await session.execute(
            text(
                'SELECT "userId", "auctionId", "type", "occurredAt" '
                'FROM "Interaction" WHERE "occurredAt" <= :now'
            ),
            {"now": now},
        )
    ).all()
    signals = [
        Signal(UUID(str(user)), UUID(str(auction)), kind, occurred)
        for user, auction, kind, occurred in interaction_rows
    ]
    vector_rows = (
        await session.execute(text('SELECT "productId", "weights" FROM "ProductVector"'))
    ).all()
    vectors = {UUID(str(product)): vector for product, vector in vector_rows}
    profiles = profiles_at(user_id, history, signals, _utc(now))
    return rank_auctions(
        user_id,
        candidates,
        history,
        signals,
        vectors,
        profiles,
        now=now,
        confirmed_bid_ids=set(),
        weights=weights,
        limit=limit,
    )
