"""R15 with real ai_db and contract-shaped HTTP responses."""

import asyncio
import os
import sys
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import sqlalchemy_database_url
from app.migrate import upgrade
from app.projections.rest_client import AuctionRestClient, ProductRestClient, SourceNotFoundError
from app.recommend.cache import RecommendationCache
from app.recommend.fallback import RecommendationService

pytestmark = pytest.mark.integration


def test_r15_cold_start_fallback_cache_and_revalidation() -> None:
    url = os.environ.get("AI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    upgrade(url)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_scenario(url))


async def _scenario(url: str) -> None:
    now = datetime.now(UTC)
    user, other, seller, category, other_category = (uuid4() for _ in range(5))
    source, legacy, popular, own, bid, pending, expired = (uuid4() for _ in range(7))
    clock = [0.0]

    def auction(
        identifier: UUID, cat: UUID | None, hours: int, owner: UUID = seller, status: str = "ACTIVE"
    ) -> dict:
        return {
            "id": str(identifier),
            "productId": str(uuid4()),
            "sellerId": str(owner),
            "categoryId": str(cat) if cat else None,
            "status": status,
            "startTime": (now + timedelta(hours=1 if status == "PENDING" else -1)).isoformat(),
            "endTime": (now + timedelta(hours=hours)).isoformat(),
            "startingPrice": "100000",
            "currentPrice": "100000",
        }

    catalog = {
        source: auction(source, category, -1, status="ENDED"),
        legacy: auction(legacy, None, 5),
        popular: auction(popular, other_category, 2),
        own: auction(own, category, 1, owner=user),
        bid: auction(bid, category, 2),
        pending: auction(pending, other_category, 3, status="PENDING"),
        expired: auction(expired, category, 0),
    }
    remote_bids = {bid}
    list_calls: list[tuple[str, str | None]] = []
    product_calls: list[str] = []
    auction_unavailable = False

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/auctions") and auction_unavailable:
            return httpx.Response(503)
        if path == "/auctions":
            status = request.url.params["status"]
            cat = request.url.params.get("categoryId")
            list_calls.append((status, cat))
            items = [
                row
                for row in catalog.values()
                if row["status"] == status and (cat is None or row["categoryId"] == cat)
            ]
            return httpx.Response(
                200, json={"items": items, "total": len(items), "page": 1, "pageSize": 100}
            )
        if path.startswith("/products/"):
            product_calls.append(path)
            return httpx.Response(200, json={"categoryId": str(category)})
        identifier = UUID(path.split("/")[2])
        if identifier not in catalog:
            return httpx.Response(404)
        if path.endswith("/bids"):
            items = (
                [{"id": str(uuid4()), "auctionId": str(identifier), "bidderId": str(user)}]
                if identifier in remote_bids
                else []
            )
            return httpx.Response(
                200, json={"items": items, "total": len(items), "page": 1, "pageSize": 100}
            )
        return httpx.Response(200, json=catalog[identifier])

    engine = create_async_engine(sqlalchemy_database_url(url))
    factory = async_sessionmaker(engine)
    try:
        async with factory() as session, session.begin():
            await session.execute(
                text(
                    'INSERT INTO "Interaction" ("eventId", "userId", "auctionId", "type", '
                    '"occurredAt", "source") '
                    "VALUES (:event, :user, :auction, 'watch', :now, 'api')"
                ),
                {"event": str(uuid4()), "user": str(other), "auction": str(popular), "now": now},
            )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            options = {
                "timeout_seconds": 1,
                "retry_count": 0,
                "retry_backoff_seconds": 0,
                "client": http,
            }
            service = RecommendationService(
                AuctionRestClient("http://auction", **options),
                ProductRestClient("http://product", **options),
                RecommendationCache(clock=lambda: clock[0]),
            )
            async with factory() as session:
                first = await service.for_me(session, user, now=now)
                assert first.source == "cold_start"
                assert first.items[0].auction_id == popular
                assert {item.auction_id for item in first.items} == {legacy, popular, pending}
                calls = len(list_calls)
                assert await service.for_me(session, user, now=now) == first
                assert len(list_calls) == calls

                # Another user's cache cannot reuse the first user's result.
                second = await service.for_me(session, other, now=now)
                assert second.source == "fallback"
                assert second.items[0].auction_id == popular
                assert len(list_calls) > calls

                # A previously cached bid and a cancelled auction disappear immediately.
                remote_bids.add(popular)
                catalog[legacy]["status"] = "CANCELLED"
                checked = await service.for_me(session, user, now=now)
                assert [item.auction_id for item in checked.items] == [pending]

                # TTL expiry forces a new computation even while cached items are still valid.
                calls = len(list_calls)
                clock[0] = 60.0
                await service.for_me(session, user, now=now)
                assert len(list_calls) > calls

                # Restore legacy auction: filtered category search alone would miss it.
                catalog[legacy]["status"] = "ACTIVE"
                catalog[source]["status"] = "ACTIVE"
                catalog[source]["endTime"] = (now + timedelta(hours=1)).isoformat()
                product_calls.clear()
                result = await service.similar(session, user, source, now=now)
                assert result.source == "fallback"
                assert [item.auction_id for item in result.items] == [legacy, pending]
                assert product_calls == [f"/products/{catalog[legacy]['productId']}"]
                assert ("ACTIVE", str(category)) in list_calls and ("ACTIVE", None) in list_calls
                # The source auction must be checked even on a similar-cache hit.
                del catalog[source]
                with pytest.raises(SourceNotFoundError):
                    await service.similar(session, user, source, now=now)

                # A live cache must fail closed when Auction cannot verify the candidate.
                auction_unavailable = True
                unavailable = await service.for_me(session, user, now=now)
                assert unavailable.items == ()
    finally:
        async with factory() as session, session.begin():
            await session.execute(
                text('DELETE FROM "Interaction" WHERE "userId" = :user'), {"user": str(other)}
            )
        await engine.dispose()
