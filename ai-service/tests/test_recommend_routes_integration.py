"""R16 HTTP contract through FastAPI, R15 and an isolated PostgreSQL database."""

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.main import create_app
from app.migrate import upgrade
from app.projections.rest_client import AuctionRestClient, ProductRestClient
from app.recommend.fallback import RecommendationService
from tests.test_recommend_routes import token

pytestmark = pytest.mark.integration


def test_routes_run_r15_and_record_exact_returned_items(
    settings: Settings, key_pair: tuple[str, str, object]
) -> None:
    raw_url = os.environ.get("AI_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    url = validate_ai_database_url(raw_url)
    upgrade(url)
    engine = create_engine(sqlalchemy_database_url(url))
    config = settings.model_copy(update={"ai_database_url": url})
    known, cold, other, unknown, seller, category, other_category = (uuid4() for _ in range(7))
    source, favorite, unrelated, own, already_bid, expired, missing, broken = (
        uuid4() for _ in range(8)
    )
    now = datetime.now(UTC)
    products: dict[UUID, UUID] = {}

    def make_auction(
        auction_id: UUID, cat: UUID, hours: int, *, owner: UUID = seller, status: str = "ACTIVE"
    ) -> dict:
        product = products.setdefault(auction_id, uuid4())
        return {
            "id": str(auction_id),
            "productId": str(product),
            "sellerId": str(owner),
            "categoryId": str(cat),
            "status": status,
            "startTime": (now - timedelta(hours=2)).isoformat(),
            "endTime": (now + timedelta(hours=hours)).isoformat(),
            "startingPrice": "100000",
            "currentPrice": "100000",
        }

    catalog = {
        source: make_auction(source, category, -1, status="ENDED"),
        favorite: make_auction(favorite, category, 2),
        unrelated: make_auction(unrelated, other_category, 1),
        own: make_auction(own, category, 2, owner=known),
        already_bid: make_auction(already_bid, category, 2),
        expired: make_auction(expired, category, -1),
    }
    unavailable = False

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auctions":
            if unavailable:
                return httpx.Response(503)
            status, cat = request.url.params["status"], request.url.params.get("categoryId")
            rows = [
                row
                for row in catalog.values()
                if row["status"] == status and (cat is None or row["categoryId"] == cat)
            ]
            return httpx.Response(
                200, json={"items": rows, "page": 1, "pageSize": 100, "total": len(rows)}
            )
        auction = UUID(path.split("/")[2])
        if unavailable or auction == broken:
            return httpx.Response(503)
        if auction not in catalog:
            return httpx.Response(404)
        if path.endswith("/bids"):
            items = (
                [{"id": str(uuid4()), "auctionId": str(auction), "bidderId": str(known)}]
                if auction == already_bid
                else []
            )
            return httpx.Response(
                200, json={"items": items, "page": 1, "pageSize": 100, "total": len(items)}
            )
        return httpx.Response(200, json=catalog[auction])

    def headers(user: UUID) -> dict[str, str]:
        return {
            "Authorization": "Bearer " + token(key_pair[0], str(user)),
            "X-User-Id": str(other),
            "X-Request-Id": str(uuid4()),
        }

    expected_logs: list[tuple] = []
    users = (known, cold, other, unknown)

    try:
        with engine.begin() as connection:
            for auction_id, row in catalog.items():
                connection.execute(
                    text(
                        'INSERT INTO "AuctionProjection" ("auctionId", "productId", "sellerId", '
                        '"categoryId", "status", "startTime", "endTime", "startingPrice", '
                        '"currentPrice", "lastAggregateVersion", "needsEnrichment", '
                        '"createdAt", "updatedAt") VALUES (:id, :product, :seller, :category, '
                        ":status, :start, :end, 100000, 100000, 1, false, :now, :now)"
                    ),
                    {
                        "id": str(auction_id),
                        "product": row["productId"],
                        "seller": row["sellerId"],
                        "category": row["categoryId"],
                        "status": row["status"],
                        "start": datetime.fromisoformat(row["startTime"]),
                        "end": datetime.fromisoformat(row["endTime"]),
                        "now": now,
                    },
                )
            for user, auction in ((known, source), (other, favorite), (unknown, missing)):
                connection.execute(
                    text(
                        'INSERT INTO "Interaction" ("eventId", "userId", "auctionId", "type", '
                        '"occurredAt", "source") '
                        "VALUES (:event, :user, :auction, 'watch', :now, 'api')"
                    ),
                    {"event": str(uuid4()), "user": str(user), "auction": str(auction), "now": now},
                )
            model_version = uuid4()
            for auction, term in ((source, "watch"), (favorite, "watch"), (unrelated, "phone")):
                connection.execute(
                    text(
                        'INSERT INTO "ProductVector" ("productId", "modelVersion", "weights") '
                        "VALUES (:product, :version, CAST(:weights AS JSON))"
                    ),
                    {
                        "product": str(products[auction]),
                        "version": str(model_version),
                        "weights": json.dumps({term: 1.0}),
                    },
                )

        app = create_app(lambda: config)
        with TestClient(app) as client:
            mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            options = {
                "timeout_seconds": 1,
                "retry_count": 0,
                "retry_backoff_seconds": 0,
                "client": mock_http,
            }
            app.state.recommendation_service = RecommendationService(
                AuctionRestClient("http://auction", **options),
                ProductRestClient("http://product", **options),
            )

            def get(user: UUID, source_id: UUID | None = None, limit: int | None = None) -> dict:
                path = (
                    f"/api/auctions/{source_id}/similar"
                    if source_id
                    else "/api/recommendations/for-me"
                )
                auth = headers(user)
                response = client.get(
                    path, headers=auth, params={} if limit is None else {"limit": limit}
                )
                assert response.status_code == 200, response.json()
                payload = response.json()
                assert set(payload) == {"items", "source"}
                assert len(payload["items"]) <= (limit if limit is not None else 10)
                assert all(
                    set(item) == {"auctionId", "score"} and 0 <= item["score"] <= 1
                    for item in payload["items"]
                )
                expected_logs.append(
                    (
                        auth["X-Request-Id"],
                        str(user),
                        "similar" if source_id else "for_me",
                        str(source_id) if source_id else None,
                        limit if limit is not None else 10,
                        payload["source"],
                        payload["items"],
                    )
                )
                return payload

            try:
                personalized = get(known)
                assert personalized["source"] == "hybrid"
                assert personalized["items"][0]["auctionId"] == str(favorite)
                assert {item["auctionId"] for item in personalized["items"]}.isdisjoint(
                    {str(own), str(already_bid), str(expired), str(source)}
                )
                assert get(known) == personalized  # Cache hit still creates an exposure log.
                cold_result = get(cold, limit=1)
                assert cold_result["source"] == "cold_start"
                assert cold_result["items"][0]["auctionId"] == str(favorite)
                assert get(unknown, limit=2)["source"] == "fallback"

                similar = get(known, source, 1)
                assert similar == {
                    "items": [{"auctionId": str(favorite), "score": 1.0}],
                    "source": "content",
                }
                # A valid source with a valid but low-confidence vector triggers R15 fallback.
                with engine.begin() as connection:
                    connection.execute(
                        text(
                            'UPDATE "ProductVector" SET "weights" = CAST(:weights AS JSON) '
                            'WHERE "productId" = :product'
                        ),
                        {"product": str(products[source]), "weights": json.dumps({"rare": 1.0})},
                    )
                assert get(known, source, 2)["source"] == "fallback"
                for identifier, status in ((missing, 404), (broken, 503)):
                    response = client.get(
                        f"/api/auctions/{identifier}/similar", headers=headers(known)
                    )
                    assert response.status_code == status
                    assert {"code", "message", "requestId"} == set(response.json())
                unavailable = True
                empty = get(cold, limit=1)
                assert empty == {"items": [], "source": "cold_start"}
            finally:
                assert client.portal is not None
                client.portal.call(mock_http.aclose)

        with engine.connect() as connection:
            for user in users:
                rows = connection.execute(
                    text(
                        'SELECT "requestId", "userId", "kind", "sourceAuctionId", '
                        '"requestedLimit", "source", "items" FROM "RecommendationLog" '
                        'WHERE "userId" = :user'
                    ),
                    {"user": str(user)},
                ).all()
                actual = {
                    str(row[0]): (
                        str(row[0]),
                        str(row[1]),
                        row[2],
                        str(row[3]) if row[3] else None,
                        *row[4:],
                    )
                    for row in rows
                }
                expected = {row[0]: row for row in expected_logs if row[1] == str(user)}
                assert actual == expected
    finally:
        with engine.begin() as connection:
            for user in users:
                for table in ("RecommendationLog", "Interaction"):
                    connection.execute(
                        text(f'DELETE FROM "{table}" WHERE "userId" = :user'), {"user": str(user)}
                    )
            for auction_id, product_id in products.items():
                connection.execute(
                    text('DELETE FROM "ProductVector" WHERE "productId" = :id'),
                    {"id": str(product_id)},
                )
                connection.execute(
                    text('DELETE FROM "AuctionProjection" WHERE "auctionId" = :id'),
                    {"id": str(auction_id)},
                )
        engine.dispose()
