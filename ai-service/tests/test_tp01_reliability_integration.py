"""Opt-in T-P01 integration tests: duplicate, rollback, retry, and DLQ on real Postgres + RMQ."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from aio_pika import DeliveryMode, ExchangeType, Message, connect_robust
from aio_pika.exceptions import QueueEmpty
from aiormq.exceptions import ChannelNotFoundEntity
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.fraud.models import FraudCase, FraudScore
from app.fraud.post_auction import register_post_auction_fraud_handlers
from app.fraud.realtime import register_realtime_fraud_handlers
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade
from app.projections.handlers import register_projection_handlers
from app.projections.models import AuctionProjection, BidProjection

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL")
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _settings(
    database_url: str,
    rabbitmq_url: str,
    exchange_name: str,
    queue_name: str,
) -> Settings:
    return Settings(
        ai_database_url=database_url,
        jwt_public_key_path=Path("unused"),
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
        ai_environment="test",
        rabbitmq_url=rabbitmq_url,
        ai_consumer_enabled=True,
        ai_consumer_exchange=exchange_name,
        ai_consumer_queue=queue_name,
        ai_consumer_routing_keys=["auction.started", "bid.placed", "auction.ended"],
        ai_consumer_prefetch=10,
        ai_consumer_retry_count=3,
        ai_consumer_retry_ttl_ms=100,
        ai_event_schema_dir=SCHEMA_DIR,
        ai_bootstrap_enabled=False,
        ai_enrichment_enabled=False,
        ai_outbox_enabled=False,
    )


async def _wait_for(predicate: Any, timeout: float = 20.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        result = predicate()
        if asyncio.iscoroutine(result):
            result = await result
        if result:
            return
        await asyncio.sleep(0.1)
    raise AssertionError("integration condition timed out")


async def _publish_exchange(
    rabbitmq_url: str,
    exchange_name: str,
    routing_key: str,
    body: bytes,
) -> None:
    connection = await connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        exchange = await channel.declare_exchange(
            exchange_name,
            ExchangeType.TOPIC,
            durable=True,
        )
        await exchange.publish(
            Message(
                body,
                content_type="application/json",
                delivery_mode=DeliveryMode.PERSISTENT,
            ),
            routing_key=routing_key,
        )
    finally:
        await connection.close()


async def _publish_direct_queue(
    rabbitmq_url: str,
    queue_name: str,
    body: bytes,
    *,
    headers: dict[str, Any] | None = None,
) -> None:
    connection = await connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        await channel.default_exchange.publish(
            Message(
                body,
                headers=headers or {},
                content_type="application/json",
                delivery_mode=DeliveryMode.PERSISTENT,
            ),
            routing_key=queue_name,
        )
    finally:
        await connection.close()


async def _pop_dlq_message(rabbitmq_url: str, queue_name: str, timeout: float = 20.0) -> Any:
    connection = await connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        dlq = await channel.get_queue(queue_name + ".dlq", ensure=False)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            try:
                message = await dlq.get(timeout=1)
                await message.ack()
                return message
            except QueueEmpty:
                await asyncio.sleep(0.1)
        raise AssertionError(f"Timed out waiting for DLQ message on {queue_name}.dlq")
    finally:
        await connection.close()


async def _dlq_depth(rabbitmq_url: str, queue_name: str) -> int:
    connection = await connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        dlq = await channel.declare_queue(queue_name + ".dlq", durable=True, passive=True)
        return int(dlq.declaration_result.message_count or 0)
    finally:
        await connection.close()


async def _cleanup_broker(rabbitmq_url: str, exchange_name: str, queue_name: str) -> None:
    connection = await connect_robust(rabbitmq_url)
    try:
        channel = await connection.channel()
        for name in (queue_name, queue_name + ".retry", queue_name + ".dlq"):
            try:
                queue = await channel.get_queue(name, ensure=False)
                await queue.delete(if_unused=False, if_empty=False)
            except ChannelNotFoundEntity:
                pass
        try:
            exchange = await channel.get_exchange(exchange_name, ensure=False)
            await exchange.delete(if_unused=False)
        except ChannelNotFoundEntity:
            pass
    finally:
        await connection.close()


async def _cleanup_ai_db(
    session_factory: async_sessionmaker[AsyncSession],
    queue_name: str,
    auction_ids: list[UUID],
) -> None:
    async with session_factory() as session, session.begin():
        if auction_ids:
            await session.execute(
                text(
                    'DELETE FROM "OutboxEvent" WHERE "aggregateId" IN '
                    '(SELECT "id" FROM "FraudCase" WHERE "auctionId" = ANY(:auction_ids))'
                ),
                {"auction_ids": [str(aid) for aid in auction_ids]},
            )
            await session.execute(delete(FraudCase).where(FraudCase.auction_id.in_(auction_ids)))
            await session.execute(delete(FraudScore).where(FraudScore.auction_id.in_(auction_ids)))
            await session.execute(
                delete(BidProjection).where(BidProjection.auction_id.in_(auction_ids))
            )
            await session.execute(
                delete(AuctionProjection).where(AuctionProjection.auction_id.in_(auction_ids))
            )
        await session.execute(
            text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :q'),
            {"q": queue_name},
        )


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_duplicate_bid_placed_via_rabbitmq_creates_single_fraud_score() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None and RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        run_tag = uuid4().hex
        exchange_name = f"auction_exchange.tp01.{run_tag}"
        queue_name = f"queue.ai.events.tp01.{run_tag}"
        settings = _settings(database_url, RABBITMQ_URL, exchange_name, queue_name)

        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        register_realtime_fraud_handlers(registry, settings)
        consumer = RabbitMQConsumer(settings, registry, session_factory)

        auction_id = uuid4()
        product_id = uuid4()
        seller_id = uuid4()
        bidder_id = uuid4()
        started_event_id = uuid4()
        bid_event_id = uuid4()
        now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

        started_payload = {
            "eventId": str(started_event_id),
            "eventName": "auction.started",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 1,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(seller_id),
                "startTime": _iso_z(now),
                "endTime": _iso_z(now + timedelta(hours=1)),
            },
        }
        bid_payload = {
            "eventId": str(bid_event_id),
            "eventName": "bid.placed",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now + timedelta(minutes=10)),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 2,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "TP01 Camera",
                "newBidderId": str(bidder_id),
                "previousBidderId": None,
                "currentPrice": "120000",
                "currency": "VND",
                "bidTime": _iso_z(now + timedelta(minutes=10)),
            },
        }

        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")

            await _publish_exchange(
                RABBITMQ_URL,
                exchange_name,
                "auction.started",
                json.dumps(started_payload).encode("utf-8"),
            )

            async def has_started() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(AuctionProjection)
                        .where(AuctionProjection.auction_id == auction_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_started)

            raw_bid = json.dumps(bid_payload).encode("utf-8")
            await _publish_exchange(RABBITMQ_URL, exchange_name, "bid.placed", raw_bid)
            await _publish_exchange(RABBITMQ_URL, exchange_name, "bid.placed", raw_bid)

            async def has_score() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(FraudScore)
                        .where(FraudScore.source_event_id == bid_event_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_score)
            await asyncio.sleep(0.5)

            async with session_factory() as session:
                processed_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                    ),
                    {"q": queue_name, "ev": str(bid_event_id)},
                )
                bid_count = await session.scalar(
                    select(func.count())
                    .select_from(BidProjection)
                    .where(BidProjection.bid_id == bid_event_id)
                )
                score_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == bid_event_id)
                )
            assert processed_count == 1
            assert bid_count == 1
            assert score_count == 1
            assert await _dlq_depth(RABBITMQ_URL, queue_name) == 0
        finally:
            await consumer.stop()
            await _cleanup_broker(RABBITMQ_URL, exchange_name, queue_name)
            await _cleanup_ai_db(session_factory, queue_name, [auction_id])
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_duplicate_auction_ended_via_rabbitmq_creates_single_case_and_outbox() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None and RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        run_tag = uuid4().hex
        exchange_name = f"auction_exchange.tp01.{run_tag}"
        queue_name = f"queue.ai.events.tp01.{run_tag}"
        settings = _settings(database_url, RABBITMQ_URL, exchange_name, queue_name)

        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        register_post_auction_fraud_handlers(registry, settings)
        consumer = RabbitMQConsumer(settings, registry, session_factory)

        auction_id = uuid4()
        product_id = uuid4()
        seller_id = uuid4()
        bidder_id = uuid4()
        ended_event_id = uuid4()
        history_ids: list[UUID] = []
        start = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
        ended_at = start + timedelta(hours=1)

        ended_payload = {
            "eventId": str(ended_event_id),
            "eventName": "auction.ended",
            "schemaVersion": 1,
            "occurredAt": _iso_z(ended_at),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 10,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "TP01 Post-Auction",
                "productThumbnail": None,
                "sellerId": str(seller_id),
                "winnerId": str(bidder_id),
                "finalPrice": "160000",
                "currency": "VND",
                "endedAt": _iso_z(ended_at),
            },
        }

        try:
            async with session_factory() as session, session.begin():
                session.add(
                    AuctionProjection(
                        auction_id=auction_id,
                        product_id=product_id,
                        seller_id=seller_id,
                        status="ACTIVE",
                        start_time=start,
                        end_time=ended_at,
                        starting_price=Decimal("100000"),
                        last_aggregate_version=6,
                        needs_enrichment=False,
                        created_at=start,
                        updated_at=start,
                    )
                )
                for idx in range(6):
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=auction_id,
                            bidder_id=bidder_id,
                            amount=Decimal(110000 + idx * 10000),
                            occurred_at=start + timedelta(minutes=10 + idx * 5),
                            aggregate_version=idx + 1,
                            created_at=start,
                        )
                    )
                for idx in range(10):
                    history_start = start - timedelta(days=idx + 2)
                    history_id = uuid4()
                    history_ids.append(history_id)
                    session.add(
                        AuctionProjection(
                            auction_id=history_id,
                            product_id=uuid4(),
                            seller_id=seller_id,
                            status="ENDED",
                            start_time=history_start,
                            end_time=history_start + timedelta(hours=1),
                            starting_price=Decimal("100000"),
                            winner_id=uuid4(),
                            ended_at=history_start + timedelta(hours=1),
                            last_aggregate_version=2,
                            needs_enrichment=False,
                            created_at=history_start,
                            updated_at=history_start + timedelta(hours=1),
                        )
                    )
                    session.add(
                        BidProjection(
                            bid_id=uuid4(),
                            auction_id=history_id,
                            bidder_id=bidder_id,
                            amount=Decimal("120000"),
                            occurred_at=history_start + timedelta(minutes=20),
                            aggregate_version=1,
                            created_at=history_start,
                        )
                    )

            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")

            raw_ended = json.dumps(ended_payload).encode("utf-8")
            await _publish_exchange(RABBITMQ_URL, exchange_name, "auction.ended", raw_ended)
            await _publish_exchange(RABBITMQ_URL, exchange_name, "auction.ended", raw_ended)

            async def has_case() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(FraudCase)
                        .where(FraudCase.auction_id == auction_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_case)
            await asyncio.sleep(0.5)

            async with session_factory() as session:
                processed_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                    ),
                    {"q": queue_name, "ev": str(ended_event_id)},
                )
                score_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == ended_event_id)
                )
                case_count = await session.scalar(
                    select(func.count())
                    .select_from(FraudCase)
                    .where(FraudCase.auction_id == auction_id, FraudCase.bidder_id == bidder_id)
                )
                outbox_count = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "OutboxEvent" WHERE "aggregateId" = '
                        '(SELECT "id" FROM "FraudCase" '
                        'WHERE "auctionId" = :aid AND "bidderId" = :bid)'
                    ),
                    {"aid": str(auction_id), "bid": str(bidder_id)},
                )
            assert processed_count == 1
            assert score_count == 1
            assert case_count == 1
            assert outbox_count == 1
            assert await _dlq_depth(RABBITMQ_URL, queue_name) == 0
        finally:
            await consumer.stop()
            await _cleanup_broker(RABBITMQ_URL, exchange_name, queue_name)
            await _cleanup_ai_db(session_factory, queue_name, [auction_id, *history_ids])
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_injected_fault_after_processed_event_rolls_back_then_retry_succeeds() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None and RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        run_tag = uuid4().hex
        exchange_name = f"auction_exchange.tp01.{run_tag}"
        queue_name = f"queue.ai.events.tp01.{run_tag}"
        settings = _settings(database_url, RABBITMQ_URL, exchange_name, queue_name)

        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        register_realtime_fraud_handlers(registry, settings)

        bid_event_id = uuid4()
        attempts = 0
        seen_uncommitted_rows: list[tuple[int, int]] = []
        allow_retry = asyncio.Event()

        async def fault_injector(session: AsyncSession, event: IntegrationEvent) -> None:
            nonlocal attempts
            if event.event_id != str(bid_event_id):
                return
            attempts += 1
            if attempts == 1:
                proc_in_tx = int(
                    (
                        await session.execute(
                            text(
                                'SELECT COUNT(*) FROM "ProcessedEvent" '
                                'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                            ),
                            {"q": queue_name, "ev": str(bid_event_id)},
                        )
                    ).scalar_one()
                )
                score_in_tx = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(FraudScore)
                            .where(FraudScore.source_event_id == bid_event_id)
                        )
                    ).scalar_one()
                )
                seen_uncommitted_rows.append((proc_in_tx, score_in_tx))
                raise RuntimeError("injected_tp01_transient_fault")
            await allow_retry.wait()

        registry.register("bid.placed", fault_injector)
        consumer = RabbitMQConsumer(settings, registry, session_factory)

        auction_id = uuid4()
        product_id = uuid4()
        seller_id = uuid4()
        bidder_id = uuid4()
        now = datetime(2026, 12, 24, 11, 0, tzinfo=UTC)

        started_payload = {
            "eventId": str(uuid4()),
            "eventName": "auction.started",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 1,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(seller_id),
                "startTime": _iso_z(now),
                "endTime": _iso_z(now + timedelta(hours=1)),
            },
        }
        bid_payload = {
            "eventId": str(bid_event_id),
            "eventName": "bid.placed",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now + timedelta(minutes=5)),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 2,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "TP01 Rollback Camera",
                "newBidderId": str(bidder_id),
                "previousBidderId": None,
                "currentPrice": "150000",
                "currency": "VND",
                "bidTime": _iso_z(now + timedelta(minutes=5)),
            },
        }

        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")

            await _publish_exchange(
                RABBITMQ_URL,
                exchange_name,
                "auction.started",
                json.dumps(started_payload).encode("utf-8"),
            )

            async def has_started() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(AuctionProjection)
                        .where(AuctionProjection.auction_id == auction_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_started)

            raw_bid = json.dumps(bid_payload).encode("utf-8")
            await _publish_exchange(RABBITMQ_URL, exchange_name, "bid.placed", raw_bid)

            # Wait until attempt 2 arrives at the barrier (attempt 1 has fully rolled back).
            await _wait_for(lambda: attempts >= 2)
            assert seen_uncommitted_rows == [(1, 1)]

            async with session_factory() as session:
                proc_after_rb = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                    ),
                    {"q": queue_name, "ev": str(bid_event_id)},
                )
                bid_after_rb = await session.scalar(
                    select(func.count())
                    .select_from(BidProjection)
                    .where(BidProjection.bid_id == bid_event_id)
                )
                score_after_rb = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == bid_event_id)
                )
            assert proc_after_rb == 0
            assert bid_after_rb == 0
            assert score_after_rb == 0

            # Allow attempt 2 (delivered via .retry) to commit
            allow_retry.set()

            async def has_committed() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(FraudScore)
                        .where(FraudScore.source_event_id == bid_event_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_committed)

            # Re-publish duplicate after recovery -> stays at 1
            await _publish_exchange(RABBITMQ_URL, exchange_name, "bid.placed", raw_bid)
            await asyncio.sleep(0.4)

            async with session_factory() as session:
                proc_final = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:ev AS UUID)'
                    ),
                    {"q": queue_name, "ev": str(bid_event_id)},
                )
                bid_final = await session.scalar(
                    select(func.count())
                    .select_from(BidProjection)
                    .where(BidProjection.bid_id == bid_event_id)
                )
                score_final = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == bid_event_id)
                )
            assert proc_final == 1
            assert bid_final == 1
            assert score_final == 1
            assert await _dlq_depth(RABBITMQ_URL, queue_name) == 0
        finally:
            allow_retry.set()
            await consumer.stop()
            await _cleanup_broker(RABBITMQ_URL, exchange_name, queue_name)
            await _cleanup_ai_db(session_factory, queue_name, [auction_id])
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_invalid_schema_malformed_json_and_dlq_replay_recovery() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    async def scenario() -> None:
        assert DATABASE_URL is not None and RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        upgrade(database_url)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        run_tag = uuid4().hex
        exchange_name = f"auction_exchange.tp01.{run_tag}"
        queue_name = f"queue.ai.events.tp01.{run_tag}"
        settings = _settings(database_url, RABBITMQ_URL, exchange_name, queue_name)

        registry = EventHandlerRegistry()
        register_projection_handlers(registry)
        register_realtime_fraud_handlers(registry, settings)

        replay_event_id = uuid4()
        should_fail = True
        fail_attempts = 0

        async def toggleable_fault(_session: AsyncSession, event: IntegrationEvent) -> None:
            nonlocal fail_attempts
            if event.event_id == str(replay_event_id) and should_fail:
                fail_attempts += 1
                raise RuntimeError("simulated persistent error before DLQ")

        registry.register("bid.placed", toggleable_fault)
        consumer = RabbitMQConsumer(settings, registry, session_factory)

        auction_id = uuid4()
        product_id = uuid4()
        seller_id = uuid4()
        bidder_id = uuid4()
        bad_schema_event_id = uuid4()
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)

        started_payload = {
            "eventId": str(uuid4()),
            "eventName": "auction.started",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 1,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "sellerId": str(seller_id),
                "startTime": _iso_z(now),
                "endTime": _iso_z(now + timedelta(hours=1)),
            },
        }
        invalid_schema_bid = {
            "eventId": str(bad_schema_event_id),
            "eventName": "bid.placed",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now + timedelta(minutes=1)),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 2,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "Invalid price",
                "newBidderId": str(bidder_id),
                "previousBidderId": None,
                "currentPrice": "invalid-money",
                "currency": "VND",
                "bidTime": _iso_z(now + timedelta(minutes=1)),
            },
        }
        valid_replay_bid = {
            "eventId": str(replay_event_id),
            "eventName": "bid.placed",
            "schemaVersion": 1,
            "occurredAt": _iso_z(now + timedelta(minutes=2)),
            "producer": "auction",
            "aggregateId": str(auction_id),
            "aggregateVersion": 3,
            "correlationId": str(uuid4()),
            "payload": {
                "auctionId": str(auction_id),
                "productId": str(product_id),
                "productTitle": "Replay recovery item",
                "newBidderId": str(bidder_id),
                "previousBidderId": None,
                "currentPrice": "180000",
                "currency": "VND",
                "bidTime": _iso_z(now + timedelta(minutes=2)),
            },
        }

        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")

            await _publish_exchange(
                RABBITMQ_URL,
                exchange_name,
                "auction.started",
                json.dumps(started_payload).encode("utf-8"),
            )

            async def has_started() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(AuctionProjection)
                        .where(AuctionProjection.auction_id == auction_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_started)

            # Part A: Schema-invalid event goes directly to DLQ
            await _publish_exchange(
                RABBITMQ_URL,
                exchange_name,
                "bid.placed",
                json.dumps(invalid_schema_bid).encode("utf-8"),
            )
            dlq_schema_msg = await _pop_dlq_message(RABBITMQ_URL, queue_name)
            assert json.loads(dlq_schema_msg.body)["eventId"] == str(bad_schema_event_id)

            # Part B: Malformed JSON goes directly to DLQ wrapped in {"malformed": ...}
            malformed_raw = b'{"eventName":"bid.placed",'
            await _publish_exchange(RABBITMQ_URL, exchange_name, "bid.placed", malformed_raw)
            dlq_malformed_msg = await _pop_dlq_message(RABBITMQ_URL, queue_name)
            assert json.loads(dlq_malformed_msg.body) == {
                "malformed": malformed_raw.decode("utf-8")
            }

            # Part C: Transient error repeated 4 times -> rollback all 4 times -> lands in DLQ
            await _publish_exchange(
                RABBITMQ_URL,
                exchange_name,
                "bid.placed",
                json.dumps(valid_replay_bid).encode("utf-8"),
            )
            dlq_retry_msg = await _pop_dlq_message(RABBITMQ_URL, queue_name)
            assert fail_attempts == 4
            assert json.loads(dlq_retry_msg.body)["eventId"] == str(replay_event_id)
            assert int(dlq_retry_msg.headers["x-retry-count"]) == 4

            async with session_factory() as session:
                proc_before = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" IN '
                        "(CAST(:bad AS UUID), CAST(:rep AS UUID))"
                    ),
                    {"q": queue_name, "bad": str(bad_schema_event_id), "rep": str(replay_event_id)},
                )
                score_before = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.auction_id == auction_id)
                )
            assert proc_before == 0
            assert score_before == 0

            # Part D: Fix fault and replay from DLQ to main queue -> succeeds cleanly
            should_fail = False
            await _publish_direct_queue(
                RABBITMQ_URL,
                queue_name,
                dlq_retry_msg.body,
                headers={"x-retry-count": 0},
            )

            async def has_replayed_score() -> bool:
                async with session_factory() as s:
                    cnt = await s.scalar(
                        select(func.count())
                        .select_from(FraudScore)
                        .where(FraudScore.source_event_id == replay_event_id)
                    )
                    return (cnt or 0) == 1

            await _wait_for(has_replayed_score)

            async with session_factory() as session:
                proc_after = await session.scalar(
                    text(
                        'SELECT COUNT(*) FROM "ProcessedEvent" '
                        'WHERE "consumerName" = :q AND "eventId" = CAST(:rep AS UUID)'
                    ),
                    {"q": queue_name, "rep": str(replay_event_id)},
                )
                score_after = await session.scalar(
                    select(func.count())
                    .select_from(FraudScore)
                    .where(FraudScore.source_event_id == replay_event_id)
                )
            assert proc_after == 1
            assert score_after == 1
            assert await _dlq_depth(RABBITMQ_URL, queue_name) == 0
        finally:
            await consumer.stop()
            await _cleanup_broker(RABBITMQ_URL, exchange_name, queue_name)
            await _cleanup_ai_db(session_factory, queue_name, [auction_id])
            await engine.dispose()

    asyncio.run(scenario())
