"""Opt-in R14 repository check against an isolated PostgreSQL ai_db."""

import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import sqlalchemy_database_url
from app.migrate import upgrade
from app.projections.rest_client import SourceRestError
from app.recommend.rank import load_confirmed_candidates, rank_from_db

pytestmark = pytest.mark.integration


class FakeAuctionClient:
    def __init__(self, remotely_bid: UUID, unavailable: UUID) -> None:
        self.remotely_bid = remotely_bid
        self.unavailable = unavailable
        self.calls: list[UUID] = []

    async def list_bids(self, *, auction_id, page, page_size, correlation_id):
        self.calls.append(auction_id)
        if auction_id == self.unavailable:
            raise SourceRestError("unavailable")
        if auction_id == self.remotely_bid:
            return {
                "items": [
                    {
                        "id": str(uuid4()),
                        "auctionId": str(auction_id),
                        "bidderId": str(self.user_id).upper(),
                    }
                ],
                "total": 1,
                "page": page,
                "pageSize": page_size,
            }
        return {"items": [], "total": 0, "page": page, "pageSize": page_size}


def test_rank_from_db_filters_local_and_remote_bids() -> None:
    url = os.environ.get("AI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    upgrade(url)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_scenario(url))


async def _scenario(url: str) -> None:
    user, seller, product, category = (uuid4() for _ in range(4))
    allowed, remote_bid, local_bid, own, expired, unavailable = (uuid4() for _ in range(6))
    now = datetime.now(UTC)
    engine = create_async_engine(sqlalchemy_database_url(url))
    factory = async_sessionmaker(engine)
    client = FakeAuctionClient(remote_bid, unavailable)
    client.user_id = user
    try:
        async with factory() as session, session.begin():
            for auction_id, owner, end_time in (
                (allowed, seller, now + timedelta(hours=1)),
                (remote_bid, seller, now + timedelta(hours=2)),
                (local_bid, seller, now + timedelta(hours=3)),
                (own, user, now + timedelta(hours=4)),
                (expired, seller, now),
                (unavailable, seller, now + timedelta(hours=5)),
            ):
                await session.execute(
                    text(
                        'INSERT INTO "AuctionProjection" '
                        '("auctionId", "productId", "sellerId", "categoryId", '
                        '"status", "endTime", "startingPrice", '
                        '"lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt") '
                        "VALUES (:auction, :product, :seller, :category, 'ACTIVE', :end, "
                        "100000, 0, false, :now, :now)"
                    ),
                    {
                        "auction": str(auction_id),
                        "product": str(product),
                        "seller": str(owner),
                        "category": str(category),
                        "end": end_time,
                        "now": now,
                    },
                )
            await session.execute(
                text(
                    'INSERT INTO "BidProjection" '
                    '("bidId", "auctionId", "bidderId", "amount", '
                    '"occurredAt", "aggregateVersion", "createdAt") '
                    "VALUES (:bid, :auction, :user, 100000, :now, 1, :now)"
                ),
                {"bid": str(uuid4()), "auction": str(local_bid), "user": str(user), "now": now},
            )
        async with factory() as session:
            candidates = await load_confirmed_candidates(session, user, now, client)
            result = await rank_from_db(session, user, client, now=now)
        assert [item.auction_id for item in candidates] == [allowed]
        assert [item.auction_id for item in result] == [allowed]
        assert set(client.calls) == {allowed, remote_bid, unavailable}
    finally:
        async with factory() as session, session.begin():
            await session.execute(
                text('DELETE FROM "BidProjection" WHERE "auctionId" = :auction'),
                {"auction": str(local_bid)},
            )
            for auction_id in (allowed, remote_bid, local_bid, own, expired, unavailable):
                await session.execute(
                    text('DELETE FROM "AuctionProjection" WHERE "auctionId" = :auction'),
                    {"auction": str(auction_id)},
                )
        await engine.dispose()
