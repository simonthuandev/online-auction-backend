"""Opt-in R13 database checks against an isolated ai_db."""

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from aio_pika import DeliveryMode, ExchangeType, Message, connect_robust
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url
from app.main import create_app
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.recommend.interactions import accept_api_event, accept_broker_event, rebuild_profile

pytestmark = pytest.mark.integration


def test_interactions_are_idempotent_and_profile_decays() -> None:
    url = os.environ.get("AI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    upgrade(url)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_exercise(url))


async def _exercise(url: str) -> None:
    engine = create_async_engine(sqlalchemy_database_url(url))
    factory = async_sessionmaker(engine)
    user, auction, product, category = (uuid4() for _ in range(4))
    now = datetime.now(UTC)
    try:
        async with factory() as session, session.begin():
            await session.execute(
                text(
                    'INSERT INTO "AuctionProjection" '
                    '("auctionId", "productId", "categoryId", "status", '
                    '"lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt") '
                    "VALUES (:auction, :product, :category, 'ACTIVE', 0, false, :now, :now)"
                ),
                {
                    "auction": str(auction),
                    "product": str(product),
                    "category": str(category),
                    "now": now,
                },
            )
        async with factory() as session, session.begin():
            first, conflict = await accept_api_event(
                session, user, auction, "view", now - timedelta(days=14), "key-a"
            )
            assert not conflict
            repeated, conflict = await accept_api_event(
                session, user, auction, "view", now - timedelta(days=14), "key-a"
            )
            assert repeated == first and not conflict
            _, conflict = await accept_api_event(session, user, auction, "watch", now, "key-a")
            assert conflict
            watch, conflict = await accept_api_event(session, user, auction, "watch", now, "key-b")
            assert not conflict
            same_watch, _ = await accept_api_event(session, user, auction, "watch", now, "key-c")
            assert same_watch == watch
            event = IntegrationEvent(
                event_id=str(uuid4()),
                event_name="bid.placed",
                schema_version=1,
                occurred_at=now.isoformat(),
                producer="auction",
                aggregate_id=str(auction),
                aggregate_version=1,
                correlation_id=str(uuid4()),
                payload={
                    "auctionId": str(auction),
                    "newBidderId": str(user),
                    "bidTime": now.isoformat(),
                },
                demo=None,
            )
            await accept_broker_event(session, event)
            await accept_broker_event(session, event)
            ended = IntegrationEvent(
                event_id=str(uuid4()),
                event_name="auction.ended",
                schema_version=1,
                occurred_at=now.isoformat(),
                producer="auction",
                aggregate_id=str(auction),
                aggregate_version=2,
                correlation_id=str(uuid4()),
                payload={
                    "auctionId": str(auction),
                    "winnerId": str(user),
                    "endedAt": now.isoformat(),
                },
                demo=None,
            )
            await accept_broker_event(session, ended)
            await accept_broker_event(session, ended)
            await rebuild_profile(session, user, now)
            count = await session.scalar(
                text('SELECT count(*) FROM "Interaction" WHERE "userId" = :user'),
                {"user": str(user)},
            )
            score = await session.scalar(
                text(
                    'SELECT "score" FROM "UserProfile" '
                    'WHERE "userId" = :user AND "categoryId" = :category'
                ),
                {"user": str(user), "category": str(category)},
            )
            assert count == 4
            assert score is not None and abs(score - 10.5) < 0.001
    finally:
        async with factory() as session, session.begin():
            await session.execute(
                text('DELETE FROM "UserProfile" WHERE "userId" = :user'),
                {"user": str(user)},
            )
            await session.execute(
                text('DELETE FROM "InteractionRequest" WHERE "userId" = :user'),
                {"user": str(user)},
            )
            await session.execute(
                text('DELETE FROM "Interaction" WHERE "userId" = :user'),
                {"user": str(user)},
            )
            await session.execute(
                text('DELETE FROM "AuctionProjection" WHERE "auctionId" = :auction'),
                {"auction": str(auction)},
            )
        await engine.dispose()


def test_event_route_returns_stable_response(
    settings: Settings, key_pair: tuple[str, str, object]
) -> None:
    url = os.environ.get("AI_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AI_TEST_DATABASE_URL is not set")
    upgrade(url)
    user, auction = uuid4(), uuid4()
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(user),
            "role": "USER",
            "type": "access",
            "iss": "online-auction",
            "aud": "online-auction-api",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        key_pair[0],
        algorithm="RS256",
    )
    config = settings.model_copy(
        update={
            "ai_database_url": url,
            "ai_consumer_enabled": False,
            "ai_bootstrap_enabled": False,
            "ai_enrichment_enabled": False,
        }
    )
    body = {"auctionId": str(auction), "type": "view", "occurredAt": now.isoformat()}
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "r13-route-test"}
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        with TestClient(create_app(lambda: config)) as client:
            first = client.post("/api/events", json=body, headers=headers)
            repeated = client.post("/api/events", json=body, headers=headers)
            changed = client.post("/api/events", json={**body, "type": "watch"}, headers=headers)
        assert first.status_code == 202
        assert repeated.status_code == 202 and repeated.json() == first.json()
        assert changed.status_code == 409
    finally:
        asyncio.run(_remove_route_rows(url, user))


async def _remove_route_rows(url: str, user) -> None:
    engine = create_async_engine(sqlalchemy_database_url(url))
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            for table in ("UserProfile", "InteractionRequest", "Interaction"):
                await session.execute(
                    text(f'DELETE FROM "{table}" WHERE "userId" = :user'),
                    {"user": str(user)},
                )
    finally:
        await engine.dispose()


def test_rabbitmq_consumer_writes_bid_and_won_once() -> None:
    database_url = os.environ.get("AI_TEST_DATABASE_URL")
    rabbitmq_url = os.environ.get("RABBITMQ_URL")
    if not database_url or not rabbitmq_url:
        pytest.skip("AI_TEST_DATABASE_URL and RABBITMQ_URL are required")
    upgrade(database_url)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(_broker_scenario(database_url, rabbitmq_url))


async def _broker_scenario(database_url: str, rabbitmq_url: str) -> None:
    auction, product, category, user, seller = (uuid4() for _ in range(5))
    bid_id, won_id = uuid4(), uuid4()
    queue_name = f"queue.ai.events.r13.{uuid4().hex}"
    now = datetime.now(UTC)
    engine = create_async_engine(sqlalchemy_database_url(database_url))
    factory = async_sessionmaker(engine)
    settings = Settings(
        ai_database_url=database_url,
        jwt_public_key_path="unused",
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
        ai_environment="test",
        rabbitmq_url=rabbitmq_url,
        ai_consumer_enabled=True,
        ai_consumer_queue=queue_name,
        ai_consumer_exchange="auction_exchange",
        ai_consumer_routing_keys=["bid.placed", "auction.ended"],
        ai_consumer_retry_ttl_ms=100,
    )
    registry = EventHandlerRegistry()
    register_projection_handlers(registry)
    consumer = RabbitMQConsumer(settings, registry)
    connection = None
    try:
        async with factory() as session, session.begin():
            await session.execute(
                text(
                    'INSERT INTO "AuctionProjection" '
                    '("auctionId", "productId", "categoryId", "status", '
                    '"lastAggregateVersion", "needsEnrichment", "createdAt", "updatedAt") '
                    "VALUES (:auction, :product, :category, 'ACTIVE', 0, false, :now, :now)"
                ),
                {
                    "auction": str(auction),
                    "product": str(product),
                    "category": str(category),
                    "now": now,
                },
            )
        await consumer.start()
        for _ in range(200):
            if consumer.broker_status == "ready":
                break
            await asyncio.sleep(0.1)
        assert consumer.broker_status == "ready"
        connection = await connect_robust(rabbitmq_url)
        channel = await connection.channel()
        exchange = await channel.declare_exchange(
            "auction_exchange", ExchangeType.TOPIC, durable=True
        )

        async def publish(name: str, event_id, version: int, payload: dict) -> None:
            body = json.dumps(
                {
                    "eventId": str(event_id),
                    "eventName": name,
                    "schemaVersion": 1,
                    "occurredAt": now.isoformat(),
                    "producer": "auction",
                    "aggregateId": str(auction),
                    "aggregateVersion": version,
                    "correlationId": str(uuid4()),
                    "payload": payload,
                }
            ).encode()
            await exchange.publish(
                Message(body, delivery_mode=DeliveryMode.PERSISTENT), routing_key=name
            )

        async def count() -> int:
            async with factory() as session:
                value = await session.scalar(
                    text('SELECT count(*) FROM "Interaction" WHERE "userId" = :user'),
                    {"user": str(user)},
                )
                return int(value or 0)

        async def wait_for_count(expected: int) -> None:
            for _ in range(200):
                if await count() >= expected:
                    return
                await asyncio.sleep(0.1)
            raise AssertionError(f"expected {expected} interactions, got {await count()}")

        bid = {
            "auctionId": str(auction),
            "productId": str(product),
            "productTitle": "Integration auction",
            "newBidderId": str(user),
            "previousBidderId": None,
            "currentPrice": "100000",
            "currency": "VND",
            "bidTime": now.isoformat(),
        }
        await publish("bid.placed", bid_id, 1, bid)
        await wait_for_count(1)
        ended = {
            "auctionId": str(auction),
            "productId": str(product),
            "productTitle": "Integration auction",
            "productThumbnail": None,
            "sellerId": str(seller),
            "winnerId": str(user),
            "finalPrice": "100000",
            "currency": "VND",
            "endedAt": now.isoformat(),
        }
        await publish("auction.ended", won_id, 2, ended)
        await wait_for_count(2)
        await publish("bid.placed", bid_id, 1, bid)
        await publish("auction.ended", won_id, 2, ended)
        await asyncio.sleep(0.5)
        async with factory() as session:
            rows = (
                (
                    await session.execute(
                        text('SELECT "type" FROM "Interaction" WHERE "userId" = :user'),
                        {"user": str(user)},
                    )
                )
                .scalars()
                .all()
            )
            score = await session.scalar(
                text('SELECT "score" FROM "UserProfile" WHERE "userId" = :user'),
                {"user": str(user)},
            )
            processed = await session.scalar(
                text('SELECT count(*) FROM "ProcessedEvent" WHERE "consumerName" = :queue'),
                {"queue": queue_name},
            )
        assert sorted(rows) == ["bid", "won"]
        assert score is not None and abs(score - 8.0) < 0.01
        assert processed == 2
    finally:
        await consumer.stop()
        if connection is not None:
            channel = await connection.channel()
            for name in (queue_name, queue_name + ".retry", queue_name + ".dlq"):
                queue = await channel.get_queue(name, ensure=False)
                await queue.delete(if_unused=False, if_empty=False)
            await connection.close()
        async with factory() as session, session.begin():
            for table in ("UserProfile", "Interaction"):
                await session.execute(
                    text(f'DELETE FROM "{table}" WHERE "userId" = :user'),
                    {"user": str(user)},
                )
            await session.execute(
                text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue'),
                {"queue": queue_name},
            )
            await session.execute(
                text('DELETE FROM "BidProjection" WHERE "auctionId" = :auction'),
                {"auction": str(auction)},
            )
            await session.execute(
                text('DELETE FROM "AuctionProjection" WHERE "auctionId" = :auction'),
                {"auction": str(auction)},
            )
        await engine.dispose()
