"""T-R01: check recommendation profiles, eligibility, caching and request deduplication."""

import asyncio
import os
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.main import create_app
from app.migrate import upgrade
from app.projections.rest_client import AuctionRestClient, ProductRestClient
from app.recommend.cache import (
    CacheKey,
    RecommendationCache,
    RecommendationItem,
    RecommendationResult,
)
from app.recommend.fallback import RecommendationService, rank_cold_start
from app.recommend.interactions import decayed_weight
from app.recommend.rank import Candidate, ProfileSignal, Signal, profiles_at, rank_auctions
from tests.test_recommend_routes import token

NOW = datetime(2026, 12, 20, tzinfo=UTC)
USER = UUID(int=1)
OTHER = UUID(int=2)
SELLER = UUID(int=3)
CATEGORY = UUID(int=4)
OTHER_CATEGORY = UUID(int=5)


def candidate(number: int, **changes) -> Candidate:
    return replace(
        Candidate(
            UUID(int=number),
            UUID(int=100 + number),
            SELLER,
            CATEGORY,
            "ACTIVE",
            NOW - timedelta(hours=1),
            NOW + timedelta(hours=2),
            Decimal("100000"),
        ),
        **changes,
    )


@pytest.mark.parametrize(
    ("kind", "weight"),
    [("view", 1.0), ("watch", 2.0), ("bid", 3.0), ("won", 5.0)],
)
def test_interaction_weights_decay_continuously(kind: str, weight: float) -> None:
    assert decayed_weight(kind, NOW, NOW) == weight
    assert decayed_weight(kind, NOW - timedelta(days=7), NOW) == pytest.approx(
        weight * 0.7071067811865476
    )
    assert decayed_weight(kind, NOW - timedelta(days=14), NOW) == weight / 2
    assert decayed_weight(kind, NOW - timedelta(days=28), NOW) == weight / 4


def test_profile_matches_hand_calculated_category_scores_and_weighted_price() -> None:
    viewed = candidate(10)
    watched = candidate(11, price=Decimal("300000"))
    bid = candidate(12, price=Decimal("200000"))
    won = candidate(13, price=None)
    unknown_price = candidate(14, category_id=OTHER_CATEGORY, price=None)
    missing_category = candidate(15, category_id=None)
    history = {
        item.auction_id: item
        for item in (viewed, watched, bid, won, unknown_price, missing_category)
    }
    signals = [
        Signal(USER, viewed.auction_id, "view", NOW),
        Signal(USER, watched.auction_id, "watch", NOW - timedelta(days=14)),
        Signal(USER, bid.auction_id, "bid", NOW - timedelta(days=28)),
        Signal(USER, won.auction_id, "won", NOW),
        Signal(USER, unknown_price.auction_id, "view", NOW),
        Signal(USER, missing_category.auction_id, "won", NOW),
        Signal(USER, UUID(int=99), "won", NOW),
        Signal(USER, watched.auction_id, "won", NOW + timedelta(seconds=1)),
        Signal(OTHER, watched.auction_id, "won", NOW),
    ]

    result = {row.category_id: row for row in profiles_at(USER, history, signals, NOW)}
    assert result.keys() == {CATEGORY, OTHER_CATEGORY}
    assert result[CATEGORY].score == pytest.approx(7.75)
    # Only signals with a price contribute to the weighted mean.
    assert result[CATEGORY].price_mean == pytest.approx(200000)
    assert result[OTHER_CATEGORY] == ProfileSignal(OTHER_CATEGORY, 1.0, None)
    assert profiles_at(OTHER, history, signals, NOW) == [ProfileSignal(CATEGORY, 5.0, 300000)]


def test_empty_history_and_catalog_have_safe_results() -> None:
    assert profiles_at(USER, {}, [], NOW) == []
    assert profiles_at(USER, {}, [Signal(USER, UUID(int=10), "view", NOW)], NOW) == []
    assert rank_auctions(USER, [], {}, [], {}, [], now=NOW, confirmed_bid_ids=set()) == []
    assert rank_cold_start([], [], NOW, 10) == RecommendationResult((), "cold_start")


def test_rank_filters_ownership_bids_closed_expired_and_pending_boundaries() -> None:
    active = candidate(20)
    pending = candidate(
        21,
        status="PENDING",
        start_time=NOW + timedelta(hours=24),
        end_time=NOW + timedelta(hours=26),
    )
    local_bid = candidate(22)
    remote_bid = candidate(23)
    candidates = [
        active,
        pending,
        active,
        local_bid,
        remote_bid,
        candidate(24, seller_id=USER),
        candidate(25, status="ENDED"),
        candidate(26, status="CANCELLED"),
        candidate(27, end_time=NOW),
        candidate(28, status="PENDING", start_time=NOW),
        candidate(29, status="PENDING", start_time=NOW + timedelta(hours=24, seconds=1)),
        candidate(30, seller_id=None),
        candidate(31, end_time=None),
    ]
    # Bids by a different user must not exclude our eligible auction.
    signals = [
        Signal(USER, local_bid.auction_id, "bid", NOW),
        Signal(OTHER, active.auction_id, "bid", NOW),
    ]
    results = rank_auctions(
        USER,
        candidates,
        {},
        signals,
        {},
        [],
        now=NOW,
        confirmed_bid_ids={remote_bid.auction_id},
    )
    assert [item.auction_id for item in results] == [active.auction_id, pending.auction_id]
    assert all(0.0 <= item.score <= 1.0 for item in results)


def test_cold_start_without_interactions_uses_time_and_deduplicates() -> None:
    first = candidate(40, end_time=NOW + timedelta(hours=1))
    second = candidate(41, end_time=NOW + timedelta(hours=1))
    later = candidate(42, end_time=NOW + timedelta(hours=2))

    result = rank_cold_start([later, second, first, second], [], NOW, 2)
    assert result == RecommendationResult(
        (RecommendationItem(first.auction_id, 0.0), RecommendationItem(second.auction_id, 0.0)),
        "cold_start",
    )


def test_cache_isolated_entries_expire_without_sliding_the_deadline() -> None:
    clock = [0.0]
    cache = RecommendationCache(ttl_seconds=60, clock=lambda: clock[0])
    first = CacheKey(USER, "for_me", 2)
    second = CacheKey(OTHER, "for_me", 2)
    first_result = RecommendationResult((RecommendationItem(UUID(int=50), 0.8),), "hybrid")
    second_result = RecommendationResult((RecommendationItem(UUID(int=51), 1.0),), "cold_start")
    cache.put(first, first_result)
    clock[0] = 20
    cache.put(second, second_result)

    for time in (30, 59.999):
        clock[0] = time
        assert cache.get(first) == first_result
        assert cache.get(second) == second_result
        assert cache.get(CacheKey(USER, "for_me", 1)) is None
        assert cache.get(CacheKey(USER, "similar", 2, UUID(int=50))) is None
    clock[0] = 60
    assert cache.get(first) is None
    assert cache.get(second) == second_result
    cache.put(first, second_result)
    clock[0] = 80
    assert cache.get(second) is None
    assert cache.get(first) == second_result


@pytest.fixture
def recommendation_database(settings: Settings) -> Iterator[tuple[Settings, Engine]]:
    raw_url = os.environ.get("AI_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    url = validate_ai_database_url(raw_url)
    previous_policy = asyncio.get_event_loop_policy()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        upgrade(url)
        engine = create_engine(sqlalchemy_database_url(url))
        try:
            yield settings.model_copy(update={"ai_database_url": url}), engine
        finally:
            engine.dispose()
    finally:
        asyncio.set_event_loop_policy(previous_policy)


@pytest.mark.integration
def test_duplicate_event_requests_preserve_profiles_and_isolate_users(
    recommendation_database: tuple[Settings, Engine],
    key_pair: tuple[str, str, object],
) -> None:
    settings, engine = recommendation_database
    user, other, cold, first, second, category = (uuid4() for _ in range(6))
    now = datetime.now(UTC) - timedelta(seconds=2)

    def auth(user_id: UUID, key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token(key_pair[0], str(user_id))}",
            "Idempotency-Key": key,
        }

    def event(auction_id: UUID, kind: str, when: datetime) -> dict[str, str]:
        return {"auctionId": str(auction_id), "type": kind, "occurredAt": when.isoformat()}

    try:
        with engine.begin() as connection:
            for auction_id, price in ((first, 100000), (second, 300000)):
                connection.execute(
                    text(
                        'INSERT INTO "AuctionProjection" ("auctionId", "productId", "categoryId", '
                        '"status", "startingPrice", "currentPrice", "lastAggregateVersion", '
                        '"needsEnrichment", "createdAt", "updatedAt") '
                        "VALUES (:auction, :product, :category, 'ACTIVE', :price, :price, "
                        "0, false, :now, :now)"
                    ),
                    {
                        "auction": str(auction_id),
                        "product": str(uuid4()),
                        "category": str(category),
                        "price": price,
                        "now": now,
                    },
                )

        old_view = event(first, "view", now - timedelta(days=14))
        watch = event(second, "watch", now)
        new_view = event(first, "view", now)
        with TestClient(create_app(lambda: settings)) as client:
            initial = client.post("/api/events", json=old_view, headers=auth(user, "same-key"))
            assert initial.status_code == 202
            replay = client.post("/api/events", json=old_view, headers=auth(user, "same-key"))
            assert replay.status_code == 202 and replay.json() == initial.json()
            conflicting = client.post("/api/events", json=watch, headers=auth(user, "same-key"))
            assert conflicting.status_code == 409

            other_request = client.post(
                "/api/events", json=old_view, headers=auth(other, "same-key")
            )
            assert other_request.status_code == 202
            assert other_request.json()["eventId"] != initial.json()["eventId"]

            watched = client.post("/api/events", json=watch, headers=auth(user, "watch-1"))
            duplicate_watch = client.post("/api/events", json=watch, headers=auth(user, "watch-2"))
            assert watched.status_code == duplicate_watch.status_code == 202
            assert watched.json() == duplicate_watch.json()

            barrier = Barrier(4, timeout=10)
            duplicate_headers = auth(user, "parallel")

            def send_duplicate(_: int) -> httpx.Response:
                barrier.wait()
                return client.post("/api/events", json=new_view, headers=duplicate_headers)

            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(send_duplicate, range(4)))
            assert all(response.status_code == 202 for response in responses)
            assert len({response.json()["eventId"] for response in responses}) == 1

        with engine.connect() as connection:
            counts = {
                str(row[0]): row[1]
                for row in connection.execute(
                    text(
                        'SELECT "userId", count(*) FROM "Interaction" '
                        'WHERE "userId" IN (:user, :other) GROUP BY "userId"'
                    ),
                    {"user": str(user), "other": str(other)},
                )
            }
            assert counts == {str(user): 3, str(other): 1}
            reservations = connection.execute(
                text(
                    'SELECT "idempotencyKey", "eventId" FROM "InteractionRequest" '
                    'WHERE "userId" = :user'
                ),
                {"user": str(user)},
            ).all()
            by_key = {row[0]: str(row[1]) for row in reservations}
            assert by_key == {
                "same-key": initial.json()["eventId"],
                "watch-1": watched.json()["eventId"],
                "watch-2": watched.json()["eventId"],
                "parallel": responses[0].json()["eventId"],
            }
            for user_id, score, price in ((user, 3.5, 750000 / 3.5), (other, 0.5, 100000)):
                rows = connection.execute(
                    text(
                        'SELECT "categoryId", score, "priceMean" FROM "UserProfile" '
                        'WHERE "userId" = :user'
                    ),
                    {"user": str(user_id)},
                ).all()
                assert len(rows) == 1 and str(rows[0][0]) == str(category)
                assert rows[0][1] == pytest.approx(score, abs=0.001)
                assert rows[0][2] == pytest.approx(price)
            assert (
                connection.execute(
                    text('SELECT count(*) FROM "UserProfile" WHERE "userId" = :user'),
                    {"user": str(cold)},
                ).scalar_one()
                == 0
            )
    finally:
        with engine.begin() as connection:
            for user_id in (user, other):
                for table in ("UserProfile", "InteractionRequest", "Interaction"):
                    connection.execute(
                        text(f'DELETE FROM "{table}" WHERE "userId" = :user'),
                        {"user": str(user_id)},
                    )
            connection.execute(
                text('DELETE FROM "AuctionProjection" WHERE "auctionId" IN (:first, :second)'),
                {"first": str(first), "second": str(second)},
            )


@pytest.mark.integration
def test_cold_start_cache_reuses_only_eligible_results_for_each_user(
    recommendation_database: tuple[Settings, Engine],
    key_pair: tuple[str, str, object],
) -> None:
    settings, engine = recommendation_database
    user, other, seller, category = (uuid4() for _ in range(4))
    own, other_own, already_bid, common, closed, expired, pending, far, newcomer = (
        uuid4() for _ in range(9)
    )
    now = datetime.now(UTC)
    clock = [0.0]
    listing_calls: list[tuple[str, str | None]] = []
    bid_history = {already_bid: {user}}

    def auction(
        identifier: UUID,
        owner: UUID = seller,
        *,
        status: str = "ACTIVE",
        starts: int = -1,
        ends: int = 2,
    ) -> dict:
        return {
            "id": str(identifier),
            "productId": str(uuid4()),
            "sellerId": str(owner),
            "categoryId": str(category),
            "status": status,
            "startTime": (now + timedelta(hours=starts)).isoformat(),
            "endTime": (now + timedelta(hours=ends)).isoformat(),
            "startingPrice": "100000",
            "currentPrice": "100000",
        }

    catalog = {
        own: auction(own, user),
        other_own: auction(other_own, other),
        already_bid: auction(already_bid),
        common: auction(common),
        closed: auction(closed, status="ENDED", starts=-3, ends=-1),
        expired: auction(expired, ends=-1),
        pending: auction(pending, status="PENDING", starts=1, ends=3),
        far: auction(far, status="PENDING", starts=25, ends=27),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auctions":
            status = request.url.params["status"]
            category_filter = request.url.params.get("categoryId")
            listing_calls.append((status, category_filter))
            rows = [
                item
                for item in catalog.values()
                if item["status"] == status
                and (category_filter is None or item["categoryId"] == category_filter)
            ]
        elif path.endswith("/bids"):
            identifier = UUID(path.split("/")[2])
            rows = [
                {"id": str(uuid4()), "auctionId": str(identifier), "bidderId": str(bidder)}
                for bidder in bid_history.get(identifier, set())
            ]
        else:
            identifier = UUID(path.split("/")[2])
            return (
                httpx.Response(200, json=catalog[identifier])
                if identifier in catalog
                else (httpx.Response(404))
            )
        return httpx.Response(
            200,
            json={
                "items": rows,
                "total": len(rows),
                "page": 1,
                "pageSize": 100,
            },
        )

    try:
        app = create_app(lambda: settings)
        with TestClient(app) as client:
            http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            options = {
                "timeout_seconds": 1,
                "retry_count": 0,
                "retry_backoff_seconds": 0,
                "client": http,
            }
            cache = RecommendationCache(ttl_seconds=60, clock=lambda: clock[0])
            app.state.recommendation_service = RecommendationService(
                AuctionRestClient("http://auction", **options),
                ProductRestClient("http://product", **options),
                cache,
            )

            def get(user_id: UUID) -> dict:
                response = client.get(
                    "/api/recommendations/for-me",
                    headers={"Authorization": f"Bearer {token(key_pair[0], str(user_id))}"},
                )
                assert response.status_code == 200, response.json()
                result = response.json()
                assert result["source"] == "cold_start"
                assert all(0 <= item["score"] <= 1 for item in result["items"])
                return result

            def ids(result: dict) -> set[UUID]:
                return {UUID(item["auctionId"]) for item in result["items"]}

            try:
                first_result = get(user)
                assert ids(first_result) == {other_own, common, pending}
                calls = len(listing_calls)
                assert get(user) == first_result
                assert len(listing_calls) == calls

                other_result = get(other)
                assert ids(other_result) == {own, already_bid, common, pending}
                assert len(listing_calls) > calls
                calls = len(listing_calls)
                assert get(other) == other_result
                assert len(listing_calls) == calls

                # A new bid and a closed auction invalidate an otherwise fresh cached list.
                bid_history[common] = {user}
                catalog[other_own]["status"] = "CANCELLED"
                assert ids(get(user)) == {pending}
                assert len(listing_calls) > calls

                catalog[newcomer] = auction(newcomer, ends=1)
                clock[0] = 59.999
                calls = len(listing_calls)
                assert ids(get(user)) == {pending}
                assert len(listing_calls) == calls
                clock[0] = 60
                assert ids(get(user)) == {pending, newcomer}
                assert len(listing_calls) > calls

                # A genuine empty list is not retained until the TTL expires.
                for item in catalog.values():
                    item["status"] = "ENDED"
                assert get(user)["items"] == []
                assert cache.get(CacheKey(user, "for_me", 10)) is None
                catalog[newcomer]["status"] = "ACTIVE"
                assert ids(get(user)) == {newcomer}
            finally:
                assert client.portal is not None
                client.portal.call(http.aclose)
    finally:
        with engine.begin() as connection:
            connection.execute(
                text('DELETE FROM "RecommendationLog" WHERE "userId" IN (:user, :other)'),
                {"user": str(user), "other": str(other)},
            )
