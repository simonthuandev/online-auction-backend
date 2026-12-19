import asyncio
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from aio_pika import DeliveryMode, ExchangeType, Message, connect_robust
from aio_pika.exceptions import QueueEmpty
from aiormq.exceptions import ChannelNotFoundEntity
from sqlalchemy import create_engine, text

from app.config import Settings, validate_ai_database_url
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.registry import EventHandlerRegistry
from app.migrate import upgrade

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL")
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


def _settings(
    database_url: str,
    rabbitmq_url: str,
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
        ai_consumer_queue=queue_name,
        ai_consumer_exchange="auction_exchange",
        ai_consumer_routing_keys=["bid.placed"],
        ai_consumer_prefetch=10,
        ai_consumer_retry_count=3,
        ai_consumer_retry_ttl_ms=100,
        ai_event_schema_dir=SCHEMA_DIR,
    )


def _event(event_id: str) -> dict[str, Any]:
    return {
        "eventId": event_id,
        "eventName": "bid.placed",
        "schemaVersion": 1,
        "occurredAt": "2026-10-25T00:00:00.000Z",
        "producer": "auction",
        "aggregateId": str(uuid4()),
        "aggregateVersion": 1,
        "correlationId": str(uuid4()),
        "payload": {
            "auctionId": str(uuid4()),
            "productId": str(uuid4()),
            "productTitle": "Integration test",
            "newBidderId": str(uuid4()),
            "previousBidderId": None,
            "currentPrice": "100000",
            "currency": "VND",
            "bidTime": "2026-10-25T00:00:00.000Z",
        },
    }


async def _wait_for(predicate, timeout: float = 20) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("integration condition timed out")


async def _publish(body: bytes, routing_key: str = "bid.placed") -> None:
    assert RABBITMQ_URL is not None
    connection = await connect_robust(RABBITMQ_URL)
    try:
        channel = await connection.channel()
        exchange = await channel.declare_exchange(
            "auction_exchange",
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


async def _get_dlq(queue_name: str, timeout: float = 20):
    assert RABBITMQ_URL is not None
    connection = await connect_robust(RABBITMQ_URL)
    try:
        channel = await connection.channel()
        queue = await channel.get_queue(queue_name + ".dlq", ensure=False)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            try:
                message = await queue.get(timeout=1)
                break
            except QueueEmpty:
                await asyncio.sleep(0.1)
        else:
            raise AssertionError("DLQ message timed out")
        await message.ack()
        return message.body
    finally:
        await connection.close()


async def _delete_queues(queue_name: str) -> None:
    assert RABBITMQ_URL is not None
    connection = await connect_robust(RABBITMQ_URL)
    try:
        channel = await connection.channel()
        for name in (queue_name, queue_name + ".retry", queue_name + ".dlq"):
            try:
                queue = await channel.get_queue(name, ensure=False)
                await queue.delete(if_unused=False, if_empty=False)
            except ChannelNotFoundEntity:
                pass
    finally:
        await connection.close()


def _prepare_database(database_url: str, run_id: str, queue_name: str) -> None:
    upgrade(database_url)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'CREATE TABLE IF NOT EXISTS "ConsumerProbe" '
                    '("runId" UUID PRIMARY KEY, "attempt" INTEGER NOT NULL)'
                )
            )
            connection.execute(
                text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue_name'),
                {"queue_name": queue_name},
            )
            connection.execute(
                text('DELETE FROM "ConsumerProbe" WHERE "runId" = :run_id'),
                {"run_id": run_id},
            )
    finally:
        engine.dispose()


def _cleanup_database(database_url: str, run_id: str, queue_name: str) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text('DELETE FROM "ProcessedEvent" WHERE "consumerName" = :queue_name'),
                {"queue_name": queue_name},
            )
            connection.execute(
                text('DELETE FROM "ConsumerProbe" WHERE "runId" = :run_id'),
                {"run_id": run_id},
            )
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_duplicate_event_runs_handler_once() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        queue_name = f"queue.ai.events.test.{run_id}"
        settings = _settings(database_url, RABBITMQ_URL, queue_name)
        _prepare_database(database_url, run_id, queue_name)
        calls = 0
        registry = EventHandlerRegistry()

        async def handler(session, event) -> None:
            nonlocal calls
            calls += 1
            await session.execute(
                text('INSERT INTO "ConsumerProbe" ("runId","attempt") VALUES (:run_id, 1)'),
                {"run_id": run_id},
            )

        registry.register("bid.placed", handler)
        consumer = RabbitMQConsumer(settings, registry)
        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")
            body = json.dumps(_event(str(uuid4()))).encode("utf-8")
            await _publish(body)
            await _publish(body)
            await _wait_for(lambda: calls == 1)
            await asyncio.sleep(0.5)
            assert calls == 1
        finally:
            await consumer.stop()
            await _delete_queues(queue_name)
            _cleanup_database(database_url, run_id, queue_name)

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_handler_failure_rolls_back_then_reaches_dlq() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        queue_name = f"queue.ai.events.test.{run_id}"
        settings = _settings(database_url, RABBITMQ_URL, queue_name)
        _prepare_database(database_url, run_id, queue_name)
        calls = 0
        registry = EventHandlerRegistry()

        async def handler(session, event) -> None:
            nonlocal calls
            calls += 1
            await session.execute(
                text('INSERT INTO "ConsumerProbe" ("runId","attempt") VALUES (:run_id, 1)'),
                {"run_id": run_id},
            )
            raise RuntimeError("integration transient failure")

        registry.register("bid.placed", handler)
        consumer = RabbitMQConsumer(settings, registry)
        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")
            body = json.dumps(_event(str(uuid4()))).encode("utf-8")
            await _publish(body)
            dlq_body = await _get_dlq(queue_name, timeout=20)
            assert json.loads(dlq_body) == json.loads(body)
            assert calls == 4
        finally:
            await consumer.stop()
            await _delete_queues(queue_name)
            _cleanup_database(database_url, run_id, queue_name)

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_malformed_json_is_wrapped_in_dlq() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        queue_name = f"queue.ai.events.test.{run_id}"
        settings = _settings(database_url, RABBITMQ_URL, queue_name)
        _prepare_database(database_url, run_id, queue_name)
        consumer = RabbitMQConsumer(settings, EventHandlerRegistry())
        raw = b'{"eventName":"bid.placed",'
        try:
            await consumer.start()
            await _wait_for(lambda: consumer.broker_status == "ready")
            await _publish(raw)
            dlq_body = await _get_dlq(queue_name)
            assert json.loads(dlq_body) == {"malformed": raw.decode("utf-8")}
        finally:
            await consumer.stop()
            await _delete_queues(queue_name)
            _cleanup_database(database_url, run_id, queue_name)

    asyncio.run(scenario())
