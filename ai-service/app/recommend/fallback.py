"""R15 recommendation orchestration for the R16 HTTP routes."""

import asyncio
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.projections.models import AuctionProjection, BidProjection
from app.projections.rest_client import (
    AuctionRestClient,
    ProductRestClient,
    SourceResponseError,
    SourceRestError,
)
from app.recommend.cache import (
    CacheKey,
    RecommendationCache,
    RecommendationItem,
    RecommendationResult,
)
from app.recommend.content import AuctionContent, rank_similar_auctions
from app.recommend.interactions import decayed_weight
from app.recommend.rank import (
    Candidate,
    Signal,
    _confirm_no_bid,
    eligible,
    profiles_at,
    rank_from_db,
)

PAGE_SIZE = 100
CONCURRENCY = 8
MIN_SCORE = 0.15


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timestamp must have a timezone")
    return result.astimezone(UTC)


def _candidate(row: Mapping[str, Any]) -> Candidate:
    category = row.get("categoryId")
    price = Decimal(row.get("currentPrice") or row["startingPrice"])
    if not price.is_finite() or price < 0:
        raise ValueError("invalid price")
    return Candidate(
        UUID(row["id"]),
        UUID(row["productId"]),
        UUID(row["sellerId"]),
        UUID(category) if category is not None else None,
        row["status"],
        _timestamp(row["startTime"]),
        _timestamp(row["endTime"]),
        price,
    )


def _limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50")


def rank_cold_start(
    candidates: Iterable[Candidate],
    signals: Iterable[Signal],
    now: datetime,
    limit: int,
) -> RecommendationResult:
    """Rank verified candidates by time-decayed popularity, then expiry and UUID."""
    _limit(limit)
    totals: dict[UUID, float] = defaultdict(float)
    for signal in signals:
        if signal.occurred_at <= now:
            totals[signal.auction_id] += decayed_weight(signal.kind, signal.occurred_at, now)
    unique = {item.auction_id: item for item in candidates}
    maximum = max((totals[key] for key in unique), default=0.0)
    ordered = sorted(
        unique.values(),
        key=lambda item: (
            -totals[item.auction_id],
            item.end_time or datetime.max.replace(tzinfo=UTC),
            item.auction_id,
        ),
    )
    return RecommendationResult(
        tuple(
            RecommendationItem(
                item.auction_id, totals[item.auction_id] / maximum if maximum else 0.0
            )
            for item in ordered[:limit]
        ),
        "cold_start",
    )


def rank_fallback(
    candidates: Iterable[Candidate],
    category_id: UUID | None,
    limit: int,
) -> RecommendationResult:
    """Category-first fallback with expiry and UUID tie breaking."""
    _limit(limit)
    unique = {item.auction_id: item for item in candidates}
    ordered = sorted(
        unique.values(),
        key=lambda item: (
            not (category_id is not None and item.category_id == category_id),
            item.end_time or datetime.max.replace(tzinfo=UTC),
            item.auction_id,
        ),
    )
    # Rank-based scores preserve the lexicographic order on the API's [0, 1] scale.
    return RecommendationResult(
        tuple(
            RecommendationItem(item.auction_id, 1.0 - index / len(ordered))
            for index, item in enumerate(ordered[:limit])
        ),
        "fallback",
    )


class RecommendationService:
    """Keep one instance per AI process; sessions are supplied per request."""

    def __init__(
        self,
        auction: AuctionRestClient,
        product: ProductRestClient,
        cache: RecommendationCache | None = None,
    ) -> None:
        self.auction = auction
        self.product = product
        self.cache = cache if cache is not None else RecommendationCache()

    async def _signals(self, session: AsyncSession, now: datetime) -> list[Signal]:
        rows = (
            await session.execute(
                text(
                    'SELECT "userId", "auctionId", "type", "occurredAt" FROM "Interaction" '
                    'WHERE "occurredAt" <= :now'
                ),
                {"now": now},
            )
        ).all()
        return [
            Signal(
                UUID(str(user)),
                UUID(str(auction)),
                kind,
                occurred.replace(tzinfo=UTC) if occurred.tzinfo is None else occurred,
            )
            for user, auction, kind, occurred in rows
        ]

    async def _bid_ids(self, session: AsyncSession, user: UUID) -> set[UUID]:
        projection = (
            (
                await session.execute(
                    select(BidProjection.auction_id).where(BidProjection.bidder_id == user)
                )
            )
            .scalars()
            .all()
        )
        interactions = (
            (
                await session.execute(
                    text(
                        'SELECT "auctionId" FROM "Interaction" '
                        'WHERE "userId" = :user AND "type" = \'bid\''
                    ),
                    {"user": str(user)},
                )
            )
            .scalars()
            .all()
        )
        return set(projection) | {UUID(str(value)) for value in interactions}

    async def _detail(self, auction_id: UUID) -> Candidate:
        try:
            result = _candidate(await self.auction.get_auction(auction_id, correlation_id=uuid4()))
            if result.auction_id != auction_id:
                raise ValueError("mismatched auction ID")
            return result
        except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation) as error:
            raise SourceResponseError("invalid auction metadata") from error

    async def _category(self, item: Candidate) -> Candidate:
        if item.category_id is not None:
            return item
        try:
            category = await self.product.get_category(item.product_id, correlation_id=uuid4())
            return replace(item, category_id=category)
        except SourceRestError:
            return item

    async def _verify(
        self,
        items: Iterable[Candidate],
        user: UUID,
        now: datetime,
        bid_ids: set[UUID],
        source: UUID | None = None,
    ) -> list[Candidate]:
        candidates = [
            item
            for item in items
            if item.auction_id != source and eligible(item, user, now, bid_ids)
        ]
        confirmed: list[Candidate] = []
        for start in range(0, len(candidates), CONCURRENCY):
            batch = candidates[start : start + CONCURRENCY]
            checks = await asyncio.gather(
                *(_confirm_no_bid(self.auction, item.auction_id, user) for item in batch)
            )
            confirmed.extend(item for item, ok in zip(batch, checks, strict=True) if ok)
        return confirmed

    async def _revalidate(
        self,
        result: RecommendationResult,
        user: UUID,
        now: datetime,
        bids: set[UUID],
        source: UUID | None = None,
    ) -> RecommendationResult:
        started = monotonic()

        async def confirm(item: RecommendationItem) -> Candidate | None:
            if item.auction_id in bids or item.auction_id == source:
                return None
            if not await _confirm_no_bid(self.auction, item.auction_id, user):
                return None
            try:
                return await self._detail(item.auction_id)
            except SourceRestError:
                return None

        verified: list[tuple[RecommendationItem, Candidate]] = []
        for start in range(0, len(result.items), CONCURRENCY):
            batch = result.items[start : start + CONCURRENCY]
            checks = await asyncio.gather(*(confirm(item) for item in batch))
            verified.extend(
                (item, live) for item, live in zip(batch, checks, strict=True) if live is not None
            )
        # Even an early batch can expire while later upstream checks are running.
        final_now = now + timedelta(seconds=monotonic() - started)
        return RecommendationResult(
            tuple(item for item, live in verified if eligible(live, user, final_now, bids)),
            result.source,
        )

    async def _listing(self, status: str, sort: str, category: UUID | None) -> list[Candidate]:
        page = 1
        expected_total: int | None = None
        seen: set[UUID] = set()
        output: list[Candidate] = []
        while True:
            response = await self.auction.list_auctions(
                status=status,
                sort=sort,
                page=page,
                page_size=PAGE_SIZE,
                correlation_id=uuid4(),
                category_id=category,
            )
            rows, total = response.get("items"), response.get("total")
            if (
                not isinstance(rows, list)
                or type(total) is not int
                or total < 0
                or response.get("page") != page
                or response.get("pageSize") != PAGE_SIZE
                or (expected_total is not None and total != expected_total)
                or len(rows) != min(PAGE_SIZE, max(0, total - (page - 1) * PAGE_SIZE))
            ):
                raise SourceResponseError("invalid auction page")
            expected_total = total
            for row in rows:
                try:
                    item = _candidate(row)
                    if item.auction_id in seen or item.status != status:
                        raise ValueError("inconsistent auction page")
                    seen.add(item.auction_id)
                    output.append(item)
                except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation) as error:
                    raise SourceResponseError("invalid auction listing") from error
            if len(seen) == total:
                return output
            page += 1

    async def _candidates(
        self,
        user: UUID,
        now: datetime,
        bids: set[UUID],
        category: UUID | None,
        source: UUID | None = None,
    ) -> list[Candidate]:
        # Always include unfiltered pages: old auctions with null categoryId otherwise disappear.
        filters = (category, None) if category is not None else (None,)
        jobs = [
            (status, sort, cat)
            for cat in filters
            for status, sort in (
                ("ACTIVE", "ending_soon"),
                ("PENDING", "starting_soon"),
            )
        ]
        pages = await asyncio.gather(*(self._listing(*job) for job in jobs), return_exceptions=True)
        merged: dict[UUID, Candidate] = {}
        for page in pages:
            if isinstance(page, SourceRestError):
                continue
            if isinstance(page, BaseException):
                raise page
            for item in page:
                merged[item.auction_id] = item
        confirmed = await self._verify(merged.values(), user, now, bids, source)
        if category is None:
            return confirmed
        enriched: list[Candidate] = []
        for start in range(0, len(confirmed), CONCURRENCY):
            enriched.extend(
                await asyncio.gather(
                    *(self._category(item) for item in confirmed[start : start + CONCURRENCY])
                )
            )
        return enriched

    async def _preferred_category(
        self, session: AsyncSession, user: UUID, signals: list[Signal], now: datetime
    ) -> UUID | None:
        auction_ids = {signal.auction_id for signal in signals if signal.user_id == user}
        rows = (
            (
                await session.execute(
                    select(AuctionProjection).where(AuctionProjection.auction_id.in_(auction_ids))
                )
            )
            .scalars()
            .all()
        )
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
            for row in rows
        }

        async def resolve(auction_id: UUID) -> Candidate | None:
            item = history.get(auction_id)
            if item is None:
                try:
                    item = await self._detail(auction_id)
                except SourceRestError:
                    return None
            return await self._category(item)

        missing = [
            auction_id
            for auction_id in sorted(auction_ids)
            if auction_id not in history or history[auction_id].category_id is None
        ]
        for start in range(0, len(missing), CONCURRENCY):
            resolved = await asyncio.gather(
                *(resolve(auction_id) for auction_id in missing[start : start + CONCURRENCY])
            )
            history.update((item.auction_id, item) for item in resolved if item is not None)
        profiles = profiles_at(user, history, signals, now)
        return (
            min(profiles, key=lambda row: (-row.score, row.category_id)).category_id
            if profiles
            else None
        )

    async def for_me(
        self, session: AsyncSession, user: UUID, *, now: datetime, limit: int = 10
    ) -> RecommendationResult:
        _limit(limit)
        started = monotonic()

        def current_time() -> datetime:
            return now + timedelta(seconds=monotonic() - started)

        key = CacheKey(user, "for_me", limit)
        bids = await self._bid_ids(session, user)
        cached = self.cache.get(key)
        if cached is not None:
            checked = await self._revalidate(cached, user, current_time(), bids)
            if checked.items and checked == cached:
                return checked
            self.cache.discard(key)
        signals = await self._signals(session, now)
        if not any(signal.user_id == user for signal in signals):
            candidates = await self._candidates(user, now, bids, None)
            result = rank_cold_start(candidates, signals, now, limit)
            result = await self._revalidate(result, user, current_time(), bids)
        else:
            ranked = await rank_from_db(session, user, self.auction, now=now, limit=limit)
            hybrid = RecommendationResult(
                tuple(RecommendationItem(row.auction_id, row.score) for row in ranked), "hybrid"
            )
            if (
                ranked
                and ranked[0].score >= MIN_SCORE
                and any(row.content > 0 or row.collaborative > 0 or row.price > 0 for row in ranked)
            ):
                result = await self._revalidate(hybrid, user, current_time(), bids)
            else:
                result = RecommendationResult((), "hybrid")
            if not result.items or result.items[0].score < MIN_SCORE:
                category = await self._preferred_category(session, user, signals, now)
                candidates = await self._candidates(user, now, bids, category)
                result = rank_fallback(candidates, category, limit)
                result = await self._revalidate(result, user, current_time(), bids)
        if result.items:
            self.cache.put(key, result)
        return result

    async def similar(
        self, session: AsyncSession, user: UUID, source: UUID, *, now: datetime, limit: int = 10
    ) -> RecommendationResult:
        _limit(limit)
        started = monotonic()

        def current_time() -> datetime:
            return now + timedelta(seconds=monotonic() - started)

        # Source lookup must precede cache lookup to preserve the 404/503 contract for R16.
        origin = await self._category(await self._detail(source))
        key = CacheKey(user, "similar", limit, source)
        bids = await self._bid_ids(session, user)
        cached = self.cache.get(key)
        if cached is not None:
            checked = await self._revalidate(cached, user, current_time(), bids, source)
            if checked.items and checked == cached:
                return checked
            self.cache.discard(key)
        candidates = await self._candidates(user, now, bids, origin.category_id, source)
        rows = (
            await session.execute(text('SELECT "productId", "weights" FROM "ProductVector"'))
        ).all()
        vectors = {UUID(str(product)): vector for product, vector in rows}
        ranked = rank_similar_auctions(
            AuctionContent(source, origin.product_id),
            (AuctionContent(item.auction_id, item.product_id) for item in candidates),
            vectors,
            limit=limit,
        )
        if ranked and ranked[0].score >= MIN_SCORE:
            result = RecommendationResult(
                tuple(RecommendationItem(row.auction_id, row.score) for row in ranked), "content"
            )
        else:
            result = rank_fallback(candidates, origin.category_id, limit)
        result = await self._revalidate(result, user, current_time(), bids, source)
        # A rejected high-score candidate may leave only low-confidence content results.
        if result.source == "content" and (not result.items or result.items[0].score < MIN_SCORE):
            fallback = rank_fallback(candidates, origin.category_id, limit)
            result = await self._revalidate(fallback, user, current_time(), bids, source)
        if result.items:
            self.cache.put(key, result)
        return result
