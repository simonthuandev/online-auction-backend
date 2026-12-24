import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from math import sqrt
from random import Random
from unittest.mock import AsyncMock, Mock
from uuid import UUID

import httpx
import pytest

from app.projections.rest_client import AuctionRestClient, ProductRestClient
from app.recommend.cache import RecommendationItem, RecommendationResult
from app.recommend.fallback import RecommendationService, rank_cold_start, rank_fallback
from app.recommend.rank import Candidate, Signal

NOW = datetime(2026, 12, 21, tzinfo=UTC)


def candidate(number: int, category: int, hours: int) -> Candidate:
    return Candidate(
        UUID(int=number),
        UUID(int=number + 100),
        UUID(int=1),
        UUID(int=category),
        "ACTIVE",
        NOW - timedelta(hours=1),
        NOW + timedelta(hours=hours),
        Decimal(100),
    )


def test_cold_start_uses_decayed_popularity_and_excludes_future_events() -> None:
    first, second = candidate(10, 1, 4), candidate(11, 2, 1)
    events = [
        Signal(UUID(int=5), first.auction_id, "won", NOW),
        Signal(UUID(int=6), second.auction_id, "won", NOW - timedelta(days=14)),
        Signal(UUID(int=6), second.auction_id, "won", NOW + timedelta(seconds=1)),
    ]
    result = rank_cold_start([second, first], events, NOW, 10)
    assert result.source == "cold_start"
    assert [item.auction_id for item in result.items] == [first.auction_id, second.auction_id]
    assert [item.score for item in result.items] == [1.0, 0.5]


def test_fallback_category_before_expiry_and_uuid() -> None:
    same_late, same_early, other = candidate(10, 1, 10), candidate(11, 1, 2), candidate(12, 2, 1)
    tie = candidate(13, 1, 2)
    result = rank_fallback([other, tie, same_late, same_early, other], UUID(int=1), 10)
    assert result.source == "fallback"
    assert [item.auction_id for item in result.items] == [
        same_early.auction_id,
        tie.auction_id,
        same_late.auction_id,
        other.auction_id,
    ]
    assert all(0 <= item.score <= 1 for item in result.items)


def test_revalidation_filters_auction_that_expires_during_bid_check(monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr("app.recommend.fallback.monotonic", lambda: clock[0])
    item = candidate(20, 1, 1)
    auction = AsyncMock()
    auction.get_auction.return_value = {
        "id": str(item.auction_id),
        "productId": str(item.product_id),
        "sellerId": str(item.seller_id),
        "categoryId": str(item.category_id),
        "status": "ACTIVE",
        "startTime": (NOW - timedelta(hours=1)).isoformat(),
        "endTime": (NOW + timedelta(milliseconds=100)).isoformat(),
        "currentPrice": "100",
        "startingPrice": "100",
    }

    async def delayed_bids(**kwargs):
        clock[0] = 0.25
        return {"items": [], "total": 0, "page": 1, "pageSize": 100}

    auction.list_bids.side_effect = delayed_bids
    service = RecommendationService(auction, AsyncMock())
    cached = RecommendationResult((RecommendationItem(item.auction_id, 1.0),), "cold_start")
    checked = asyncio.run(service._revalidate(cached, UUID(int=50), NOW, set()))
    assert checked.items == ()
    auction.get_auction.return_value["status"] = "ENDED"
    assert asyncio.run(service._revalidate(cached, UUID(int=50), NOW, set())).items == ()


def test_revalidation_overlaps_detail_and_bid_check_and_filters_new_bid() -> None:
    async def check() -> None:
        item = candidate(20, 1, 1)
        user = UUID(int=50)
        detail_started = asyncio.Event()
        bid_started = asyncio.Event()
        auction = AsyncMock()

        async def get_auction(*args, **kwargs):
            detail_started.set()
            await bid_started.wait()
            return {
                "id": str(item.auction_id),
                "productId": str(item.product_id),
                "sellerId": str(item.seller_id),
                "status": item.status,
                "startTime": (NOW - timedelta(hours=1)).isoformat(),
                "endTime": (NOW + timedelta(hours=1)).isoformat(),
                "currentPrice": "100",
            }

        async def list_bids(**kwargs):
            bid_started.set()
            await detail_started.wait()
            bid = {
                "id": str(UUID(int=51)),
                "auctionId": str(item.auction_id),
                "bidderId": str(user),
            }
            return {"items": [bid], "total": 1, "page": 1, "pageSize": 100}

        auction.get_auction.side_effect = get_auction
        auction.list_bids.side_effect = list_bids
        service = RecommendationService(auction, AsyncMock())
        cached = RecommendationResult((RecommendationItem(item.auction_id, 1.0),), "cold_start")
        checked = await asyncio.wait_for(service._revalidate(cached, user, NOW, set()), timeout=2)
        assert checked.items == ()

    asyncio.run(check())


@pytest.mark.parametrize("failure", ["timeout", "503"])
@pytest.mark.parametrize("score, expected_source", [(0.149, "fallback"), (0.15, "content")])
def test_similar_confidence_boundary_with_failed_bid_lookup(
    failure: str, score: float, expected_source: str
) -> None:
    """Exercise real REST clients with a reproducibly shuffled T-R03 listing (seed 42)."""
    rng = Random(42)
    user, seller, bidder, category, other_category = [
        UUID(int=rng.getrandbits(128)) for _ in range(5)
    ]

    def auction(cat: UUID | None, owner: UUID, hours: int) -> dict[str, str | None]:
        return {
            "id": str(UUID(int=rng.getrandbits(128))),
            "productId": str(UUID(int=rng.getrandbits(128))),
            "sellerId": str(owner),
            "categoryId": str(cat) if cat else None,
            "status": "ACTIVE",
            "startTime": (NOW - timedelta(hours=1)).isoformat(),
            "endTime": (NOW + timedelta(hours=hours)).isoformat(),
            "currentPrice": "100",
        }

    source = auction(category, seller, 9)
    legacy = auction(None, seller, 6)
    unrelated = auction(other_category, seller, 1)
    own = auction(category, user, 1)
    already_bid = auction(category, seller, 2)
    unverifiable = auction(category, seller, 3)
    catalog = [source, legacy, unrelated, own, already_bid, unverifiable]
    rng.shuffle(catalog)
    by_id = {item["id"]: item for item in catalog}
    product_calls = []
    bid_checks = []

    def page(items: list) -> httpx.Response:
        return httpx.Response(
            200, json={"items": items, "page": 1, "pageSize": 100, "total": len(items)}
        )

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/")
        if path[1] == "products":
            product_calls.append(path[2])
            assert path[2] == legacy["productId"]
            return httpx.Response(200, json={"category": {"id": str(category)}})
        if len(path) == 2:
            wanted = request.url.params.get("categoryId")
            return page(
                [
                    item
                    for item in catalog
                    if item["status"] == request.url.params["status"]
                    and (wanted is None or item["categoryId"] == wanted)
                ]
            )
        if len(path) == 4 and path[3] == "bids":
            bid_checks.append(path[2])
            if path[2] == unverifiable["id"]:
                if failure == "timeout":
                    raise httpx.ReadTimeout("simulated bid lookup timeout", request=request)
                return httpx.Response(503)
            if path[2] == already_bid["id"]:
                return page([{"id": str(bidder), "auctionId": path[2], "bidderId": str(user)}])
            return page([])
        return httpx.Response(200, json=by_id[path[2]])

    async def check() -> RecommendationResult:
        no_local_bids = Mock()
        no_local_bids.scalars.return_value = []
        vectors = Mock()
        vectors.all.return_value = [
            (source["productId"], {"shared": 1.0}),
            (legacy["productId"], {"shared": score, "distinct": sqrt(1 - score**2)}),
        ]
        session = AsyncMock()
        session.execute.side_effect = [no_local_bids, vectors]
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            options = {
                "timeout_seconds": 1,
                "retry_count": 0,
                "retry_backoff_seconds": 0,
                "client": http,
            }
            service = RecommendationService(
                AuctionRestClient("http://auction", **options),
                ProductRestClient("http://product", **options),
            )
            return await service.similar(session, user, UUID(str(source["id"])), now=NOW)

    result = asyncio.run(check())
    assert result.source == expected_source
    expected = [legacy] if expected_source == "content" else [legacy, unrelated]
    assert [str(item.auction_id) for item in result.items] == [item["id"] for item in expected]
    assert product_calls == [legacy["productId"]]
    assert already_bid["id"] in bid_checks and unverifiable["id"] in bid_checks
    assert own["id"] not in bid_checks and source["id"] not in bid_checks
