import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from aio_pika import ExchangeType, connect, connect_robust
from aio_pika.exceptions import QueueEmpty
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, sqlalchemy_database_url, validate_ai_database_url
from app.messaging.outbox import build_fraud_flagged_event, enqueue_event
from app.messaging.relay import OutboxRelay
from app.migrate import upgrade
from tests.integration_fixtures import load_integration_stack_config

pytestmark = pytest.mark.integration

DATABASE_URL = os.environ.get("AI_TEST_DATABASE_URL")
RABBITMQ_URL = os.environ.get("RABBITMQ_URL")

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def _prepare_database(database_url: str, run_id: str) -> None:
    upgrade(database_url)
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text('CREATE TABLE IF NOT EXISTS "OutboxProbe" ("runId" UUID PRIMARY KEY)')
            )
            connection.execute(
                text('DELETE FROM "OutboxProbe" WHERE "runId" = :run_id'),
                {"run_id": run_id},
            )
            connection.execute(
                text('DELETE FROM "OutboxEvent" WHERE "aggregateId" = :run_id'),
                {"run_id": run_id},
            )
    finally:
        engine.dispose()


def _cleanup_database(
    database_url: str,
    run_id: str,
    *case_ids: str,
) -> None:
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text('DELETE FROM "OutboxProbe" WHERE "runId" = :run_id'),
                {"run_id": run_id},
            )
            connection.execute(
                text('DELETE FROM "OutboxEvent" WHERE "aggregateId" = :run_id'),
                {"run_id": run_id},
            )
            for case_id in case_ids:
                connection.execute(
                    text('DELETE FROM "OutboxEvent" WHERE "aggregateId" = :case_id'),
                    {"case_id": case_id},
                )
    finally:
        engine.dispose()


def _outbox_settings(database_url: str, rabbitmq_url: str, run_id: str) -> Settings:
    return Settings(
        ai_database_url=database_url,
        jwt_public_key_path=Path("unused"),
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
        ai_environment="test",
        rabbitmq_url=rabbitmq_url,
        ai_consumer_enabled=False,
        ai_bootstrap_enabled=False,
        ai_enrichment_enabled=False,
        ai_outbox_enabled=True,
        ai_outbox_poll_interval_seconds=0.1,
        ai_outbox_batch_size=10,
        ai_outbox_lease_seconds=15,
        ai_outbox_backoff_min_seconds=1,
        ai_outbox_backoff_max_seconds=60,
        ai_outbox_lease_owner=f"outbox-test-{run_id}",
    )


async def _wait_for(predicate, timeout: float = 20) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.1)
    raise AssertionError("integration condition timed out")


@pytest.mark.skipif(
    not DATABASE_URL,
    reason="set AI_TEST_DATABASE_URL to the dedicated ai_db database",
)
def test_business_write_and_outbox_commit_or_roll_back_together() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        _prepare_database(database_url, run_id)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            committed_case = str(uuid4())
            committed_event = build_fraud_flagged_event(
                case_id=committed_case,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.82,
                reasons=["bid_interval"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            async with factory() as session:
                async with session.begin():
                    await session.execute(
                        text('INSERT INTO "OutboxProbe" ("runId") VALUES (:run_id)'),
                        {"run_id": run_id},
                    )
                    await enqueue_event(session, committed_event)

            async with factory() as session:
                committed = await session.execute(
                    text('SELECT COUNT(*) FROM "OutboxEvent" WHERE "aggregateId" = :case_id'),
                    {"case_id": committed_case},
                )
                probe = await session.execute(
                    text('SELECT COUNT(*) FROM "OutboxProbe" WHERE "runId" = :run_id'),
                    {"run_id": run_id},
                )
                assert committed.scalar_one() == 1
                assert probe.scalar_one() == 1

            rolled_back_case = str(uuid4())
            rolled_back_event = build_fraud_flagged_event(
                case_id=rolled_back_case,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.91,
                reasons=["bidding_ratio"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            try:
                async with factory() as session:
                    async with session.begin():
                        await session.execute(
                            text('INSERT INTO "OutboxProbe" ("runId") VALUES (:run_id)'),
                            {"run_id": rolled_back_case},
                        )
                        await enqueue_event(session, rolled_back_event)
                        raise RuntimeError("deliberate rollback")
            except RuntimeError:
                pass

            async with factory() as session:
                rolled_back = await session.execute(
                    text('SELECT COUNT(*) FROM "OutboxEvent" WHERE "aggregateId" = :case_id'),
                    {"case_id": rolled_back_case},
                )
                probe = await session.execute(
                    text('SELECT COUNT(*) FROM "OutboxProbe" WHERE "runId" = :run_id'),
                    {"run_id": rolled_back_case},
                )
                assert rolled_back.scalar_one() == 0
                assert probe.scalar_one() == 0
        finally:
            await engine.dispose()
            _cleanup_database(
                database_url,
                run_id,
                committed_case,
                rolled_back_case,
            )

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_relay_publishes_confirmed_event_and_marks_sent() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        case_id = str(uuid4())
        queue_name = f"queue.p05.test.{run_id}"
        settings = _outbox_settings(database_url, RABBITMQ_URL, run_id)
        _prepare_database(database_url, run_id)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        connection = await connect_robust(RABBITMQ_URL)
        relay = OutboxRelay(settings)
        queue = None
        channel = None
        try:
            channel = await connection.channel()
            exchange = await channel.declare_exchange(
                "ai_exchange",
                ExchangeType.TOPIC,
                durable=True,
            )
            queue = await channel.declare_queue(queue_name, durable=True)
            await queue.bind(exchange, routing_key="fraud.flagged")

            event = build_fraud_flagged_event(
                case_id=case_id,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.82,
                reasons=["bid_interval"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            async with factory() as session:
                async with session.begin():
                    await enqueue_event(session, event)

            await relay.start()
            await _wait_for(lambda: relay.broker_status == "ready")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 20
            while loop.time() < deadline:
                try:
                    message = await queue.get(timeout=1)
                    break
                except QueueEmpty:
                    await asyncio.sleep(0.1)
            else:
                raise AssertionError("relay message timed out")
            await message.ack()
            body: dict[str, Any] = json.loads(message.body)
            assert body["eventId"] == event.event_id
            assert message.routing_key == "fraud.flagged"

            await _wait_for_status(factory, case_id)
        finally:
            await relay.stop()
            if queue is not None:
                await queue.delete(if_unused=False, if_empty=False)
            if channel is not None:
                await channel.close()
            await connection.close()
            await engine.dispose()
            _cleanup_database(database_url, run_id, case_id)

    asyncio.run(scenario())


async def _outbox_status(session, case_id: str) -> str:
    result = await session.execute(
        text('SELECT status FROM "OutboxEvent" WHERE "aggregateId" = :case_id'),
        {"case_id": case_id},
    )
    return str(result.scalar_one())


async def _wait_for_status(factory, case_id: str, timeout: float = 20) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        async with factory() as session:
            status = await _outbox_status(session, case_id)
        if status == "SENT":
            return
        await asyncio.sleep(0.1)
    raise AssertionError("outbox status timed out")


def _compose(*subcommand: str) -> None:
    config = load_integration_stack_config()
    subprocess.run(
        config.compose_cmd(*subcommand),
        check=True,
        capture_output=True,
        text=True,
    )


def _broker_port_is_open(rabbitmq_url: str) -> bool:
    endpoint = urlsplit(rabbitmq_url)
    if endpoint.hostname is None or endpoint.port is None:
        return False
    try:
        with socket.create_connection(
            (endpoint.hostname, endpoint.port),
            timeout=1,
        ):
            return True
    except OSError:
        return False


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_broker_outage_keeps_pending_then_replays_same_event() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        case_id = str(uuid4())
        queue_name = f"queue.p05.outage.{run_id}"
        settings = _outbox_settings(database_url, RABBITMQ_URL, run_id)
        _prepare_database(database_url, run_id)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        connection = await connect_robust(RABBITMQ_URL)
        relay = OutboxRelay(settings)
        queue = None
        channel = None
        try:
            channel = await connection.channel()
            exchange = await channel.declare_exchange(
                "ai_exchange",
                ExchangeType.TOPIC,
                durable=True,
            )
            queue = await channel.declare_queue(queue_name, durable=True)
            await queue.bind(exchange, routing_key="fraud.flagged")

            event = build_fraud_flagged_event(
                case_id=case_id,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.83,
                reasons=["bid_interval"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            async with factory() as session:
                async with session.begin():
                    await enqueue_event(session, event)

            _compose("stop", "rabbitmq")
            await _wait_for(
                lambda: not _broker_port_is_open(RABBITMQ_URL),
                timeout=20,
            )
            await relay.start()
            await _wait_for(lambda: relay.broker_status == "degraded", timeout=10)
            async with factory() as session:
                assert await _outbox_status(session, case_id) == "PENDING"

            _compose("start", "rabbitmq")
            await _wait_for(lambda: relay.broker_status == "ready", timeout=30)
            await _wait_for_status(factory, case_id)
            message = await queue.get(timeout=20)
            body: dict[str, Any] = json.loads(message.body)
            assert body["eventId"] == event.event_id
            assert message.routing_key == "fraud.flagged"
            await message.ack()
        finally:
            _compose("start", "rabbitmq")
            await _wait_for(
                lambda: _broker_port_is_open(RABBITMQ_URL),
                timeout=30,
            )
            await relay.stop()
            if channel is not None:
                await channel.close()
            await connection.close()
            cleanup_connection = await connect(RABBITMQ_URL)
            cleanup_channel = await cleanup_connection.channel()
            await cleanup_channel.queue_delete(queue_name)
            await cleanup_channel.close()
            await cleanup_connection.close()
            await engine.dispose()
            _cleanup_database(database_url, run_id, case_id)

    asyncio.run(scenario())


@pytest.mark.skipif(
    not DATABASE_URL or not RABBITMQ_URL,
    reason="set AI_TEST_DATABASE_URL and RABBITMQ_URL",
)
def test_parallel_relays_publish_once_and_expired_lease_is_recovered() -> None:
    async def scenario() -> None:
        assert DATABASE_URL is not None
        assert RABBITMQ_URL is not None
        database_url = validate_ai_database_url(DATABASE_URL)
        run_id = str(uuid4())
        parallel_case = str(uuid4())
        lease_case = str(uuid4())
        queue_name = f"queue.p05.parallel.{run_id}"
        settings_a = _outbox_settings(database_url, RABBITMQ_URL, f"{run_id}-a")
        settings_b = _outbox_settings(database_url, RABBITMQ_URL, f"{run_id}-b")
        _prepare_database(database_url, run_id)
        engine = create_async_engine(sqlalchemy_database_url(database_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        connection = await connect_robust(RABBITMQ_URL)
        relay_a = OutboxRelay(settings_a)
        relay_b = OutboxRelay(settings_b)
        queue = None
        channel = None
        try:
            channel = await connection.channel()
            exchange = await channel.declare_exchange(
                "ai_exchange",
                ExchangeType.TOPIC,
                durable=True,
            )
            queue = await channel.declare_queue(queue_name, durable=True)
            await queue.bind(exchange, routing_key="fraud.flagged")

            parallel_event = build_fraud_flagged_event(
                case_id=parallel_case,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.84,
                reasons=["bid_interval"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            async with factory() as session:
                async with session.begin():
                    await enqueue_event(session, parallel_event)

            await relay_a.start()
            await relay_b.start()
            await _wait_for(lambda: relay_a.broker_status == "ready", timeout=20)
            await _wait_for(lambda: relay_b.broker_status == "ready", timeout=20)
            await _wait_for_status(factory, parallel_case)

            message = await queue.get(timeout=20)
            assert json.loads(message.body)["eventId"] == parallel_event.event_id
            await message.ack()
            with pytest.raises(QueueEmpty):
                await queue.get(timeout=1)

            lease_event = build_fraud_flagged_event(
                case_id=lease_case,
                auction_id=str(uuid4()),
                bidder_id=str(uuid4()),
                score=0.85,
                reasons=["bid_interval"],
                model_version="rules-v1",
                flagged_at="2026-01-01T10:00:00Z",
                correlation_id=str(uuid4()),
            )
            async with factory() as session:
                async with session.begin():
                    await enqueue_event(session, lease_event)
                    await session.execute(
                        text(
                            'UPDATE "OutboxEvent" '
                            'SET "leaseOwner" = :owner, '
                            "\"leaseUntil\" = CURRENT_TIMESTAMP - INTERVAL '1 second' "
                            'WHERE "aggregateId" = :case_id'
                        ),
                        {"owner": "expired-owner", "case_id": lease_case},
                    )

            await _wait_for_status(factory, lease_case)
            lease_message = await queue.get(timeout=20)
            assert json.loads(lease_message.body)["eventId"] == lease_event.event_id
            await lease_message.ack()
        finally:
            await relay_a.stop()
            await relay_b.stop()
            if queue is not None:
                await queue.delete(if_unused=False, if_empty=False)
            if channel is not None:
                await channel.close()
            await connection.close()
            await engine.dispose()
            _cleanup_database(database_url, run_id, parallel_case, lease_case)

    asyncio.run(scenario())
