"""Unit tests for T-P01 duplicate, rollback, retry, and DLQ behavior in ai-service."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, cast
from uuid import uuid4

import pytest
from aio_pika.abc import AbstractIncomingMessage, AbstractRobustChannel, HeadersType
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.messaging.consumer import RabbitMQConsumer
from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


@dataclass
class _FakeResult:
    row: tuple[str] | None = None

    def first(self) -> tuple[str] | None:
        return self.row


@dataclass
class _FakeStore:
    processed_events: set[tuple[str, str]] = field(default_factory=set)
    fraud_scores: list[dict[str, Any]] = field(default_factory=list)


class _FakeTransaction:
    def __init__(self, session: _FakeAsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> _FakeTransaction:
        self._session._staged_processed = set(self._session.store.processed_events)
        self._session._staged_scores = list(self._session.store.fraud_scores)
        self._session._in_tx = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self._session._in_tx = False
        if exc_type is None:
            assert self._session._staged_processed is not None
            assert self._session._staged_scores is not None
            self._session.store.processed_events = self._session._staged_processed
            self._session.store.fraud_scores = self._session._staged_scores
        self._session._staged_processed = None
        self._session._staged_scores = None


class _FakeAsyncSession:
    def __init__(self, store: _FakeStore) -> None:
        self.store = store
        self._in_tx = False
        self._staged_processed: set[tuple[str, str]] | None = None
        self._staged_scores: list[dict[str, Any]] | None = None

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        return None

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    def add_fraud_score(self, record: dict[str, Any]) -> None:
        if not self._in_tx or self._staged_scores is None:
            raise AssertionError("Writes must occur inside active transaction")
        self._staged_scores.append(record)

    async def execute(self, statement: Any, params: dict[str, Any]) -> _FakeResult:
        sql = str(statement)
        if 'INSERT INTO "ProcessedEvent"' in sql:
            assert self._in_tx and self._staged_processed is not None
            key = (str(params["consumer_name"]), str(params["event_id"]))
            if key in self._staged_processed:
                return _FakeResult(None)
            self._staged_processed.add(key)
            return _FakeResult((key[1],))
        raise AssertionError(f"Unexpected SQL statement: {sql}")


class _FakeSessionFactory:
    def __init__(self, store: _FakeStore) -> None:
        self.store = store

    def __call__(self) -> _FakeAsyncSession:
        return _FakeAsyncSession(self.store)


class _FakeDefaultExchange:
    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    async def publish(self, message: Any, routing_key: str) -> None:
        self.published.append(
            {
                "routing_key": routing_key,
                "body": message.body,
                "headers": dict(message.headers or {}),
            }
        )


class _FakeChannel:
    def __init__(self) -> None:
        self.default_exchange = _FakeDefaultExchange()


class _FakeIncomingMessage:
    def __init__(
        self,
        body: bytes,
        *,
        headers: HeadersType | None = None,
        correlation_id: str | None = None,
    ) -> None:
        self.body = body
        self.headers = headers or {}
        self.correlation_id = correlation_id or str(uuid4())
        self.acked = 0
        self.rejected = 0

    async def ack(self) -> None:
        self.acked += 1

    async def reject(self, requeue: bool = False) -> None:
        _ = requeue
        self.rejected += 1


def _settings(queue_name: str = "queue.ai.events.tp01") -> Settings:
    return Settings(
        ai_database_url="postgresql+psycopg://ai_app:test@localhost:5432/ai_db",
        jwt_public_key_path=Path("unused"),
        jwt_issuer="online-auction",
        jwt_audience="online-auction-api",
        ai_environment="test",
        ai_consumer_queue=queue_name,
        ai_consumer_retry_count=3,
        ai_event_schema_dir=SCHEMA_DIR,
    )


def _bid_placed_dict(event_id: str | None = None) -> dict[str, Any]:
    return {
        "eventId": event_id or str(uuid4()),
        "eventName": "bid.placed",
        "schemaVersion": 1,
        "occurredAt": "2026-12-24T09:00:00Z",
        "producer": "auction",
        "aggregateId": str(uuid4()),
        "aggregateVersion": 1,
        "correlationId": str(uuid4()),
        "payload": {
            "auctionId": str(uuid4()),
            "productId": str(uuid4()),
            "productTitle": "Vintage Rangefinder Camera",
            "newBidderId": str(uuid4()),
            "previousBidderId": None,
            "currentPrice": "120000",
            "currency": "VND",
            "bidTime": "2026-12-24T09:00:00Z",
        },
    }


def _build_consumer(
    store: _FakeStore,
    registry: EventHandlerRegistry,
    queue_name: str = "queue.ai.events.tp01",
) -> tuple[RabbitMQConsumer, _FakeChannel]:
    factory = cast(async_sessionmaker[AsyncSession], _FakeSessionFactory(store))
    consumer = RabbitMQConsumer(_settings(queue_name), registry, factory)
    channel = _FakeChannel()
    consumer._channel = cast(AbstractRobustChannel, channel)
    return consumer, channel


def test_duplicate_bid_placed_creates_single_fraud_score_and_processed_event() -> None:
    store = _FakeStore()
    registry = EventHandlerRegistry()
    handler_calls = 0

    async def handler(session: AsyncSession, event: IntegrationEvent) -> None:
        nonlocal handler_calls
        handler_calls += 1
        cast(_FakeAsyncSession, session).add_fraud_score(
            {"sourceEventId": event.event_id, "stage": "realtime"}
        )

    registry.register("bid.placed", handler)
    consumer, channel = _build_consumer(store, registry)

    event_id = str(uuid4())
    raw = json.dumps(_bid_placed_dict(event_id)).encode("utf-8")
    msg1 = _FakeIncomingMessage(raw)
    msg2 = _FakeIncomingMessage(raw)

    async def scenario() -> None:
        await consumer._process_message(cast(AbstractIncomingMessage, msg1))
        await consumer._process_message(cast(AbstractIncomingMessage, msg2))

    asyncio.run(scenario())

    assert handler_calls == 1
    assert store.processed_events == {("queue.ai.events.tp01", event_id)}
    assert len(store.fraud_scores) == 1
    assert msg1.acked == 1
    assert msg2.acked == 1
    assert channel.default_exchange.published == []


def test_fault_after_processed_event_rolls_back_then_retry_succeeds() -> None:
    store = _FakeStore()
    registry = EventHandlerRegistry()
    attempt = 0
    callback_runs = 0

    async def handler(session: AsyncSession, event: IntegrationEvent):
        nonlocal attempt
        attempt += 1
        cast(_FakeAsyncSession, session).add_fraud_score(
            {"sourceEventId": event.event_id, "stage": "realtime"}
        )
        if attempt == 1:
            raise RuntimeError("injected transient failure after ProcessedEvent")

        def after_commit() -> None:
            nonlocal callback_runs
            callback_runs += 1

        return after_commit

    registry.register("bid.placed", handler)
    consumer, channel = _build_consumer(store, registry)

    event_id = str(uuid4())
    raw = json.dumps(_bid_placed_dict(event_id)).encode("utf-8")
    first_msg = _FakeIncomingMessage(raw)

    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, first_msg)))

    # Attempt 1 rolled back ProcessedEvent + FraudScore and forwarded to .retry
    assert store.processed_events == set()
    assert store.fraud_scores == []
    assert callback_runs == 0
    assert first_msg.acked == 1
    assert len(channel.default_exchange.published) == 1
    retry_pub = channel.default_exchange.published[0]
    assert retry_pub["routing_key"] == "queue.ai.events.tp01.retry"
    assert retry_pub["headers"]["x-retry-count"] == 1

    # Redeliver from .retry -> succeeds cleanly
    retry_msg = _FakeIncomingMessage(retry_pub["body"], headers=retry_pub["headers"])
    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, retry_msg)))

    assert store.processed_events == {("queue.ai.events.tp01", event_id)}
    assert len(store.fraud_scores) == 1
    assert callback_runs == 1
    assert retry_msg.acked == 1
    assert len(channel.default_exchange.published) == 1

    # Duplicate delivery after recovery remains idempotent
    dup_msg = _FakeIncomingMessage(raw)
    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, dup_msg)))
    assert len(store.fraud_scores) == 1
    assert callback_runs == 1


@pytest.mark.parametrize(
    "mutate",
    [
        lambda e: e["payload"].update({"currentPrice": "not-an-integer-string"}),
        lambda e: e["payload"].pop("newBidderId"),
        lambda e: e.update({"producer": "payment"}),
        lambda e: e.update({"eventName": "payment.succeeded"}),
    ],
)
def test_schema_invalid_events_route_directly_to_dlq(mutate: Any) -> None:
    store = _FakeStore()
    registry = EventHandlerRegistry()
    consumer, channel = _build_consumer(store, registry)

    payload = _bid_placed_dict()
    mutate(payload)
    msg = _FakeIncomingMessage(json.dumps(payload).encode("utf-8"))

    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, msg)))

    assert store.processed_events == set()
    assert store.fraud_scores == []
    assert msg.acked == 1
    assert len(channel.default_exchange.published) == 1
    assert channel.default_exchange.published[0]["routing_key"] == "queue.ai.events.tp01.dlq"


def test_malformed_json_wraps_raw_payload_and_routes_to_dlq() -> None:
    store = _FakeStore()
    registry = EventHandlerRegistry()
    consumer, channel = _build_consumer(store, registry)

    raw = b'{"eventName":"bid.placed",'
    msg = _FakeIncomingMessage(raw)

    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, msg)))

    assert store.processed_events == set()
    assert msg.acked == 1
    assert len(channel.default_exchange.published) == 1
    pub = channel.default_exchange.published[0]
    assert pub["routing_key"] == "queue.ai.events.tp01.dlq"
    assert json.loads(pub["body"]) == {"malformed": raw.decode("utf-8")}


def test_exhausted_retries_roll_back_and_route_to_dlq() -> None:
    store = _FakeStore()
    registry = EventHandlerRegistry()

    async def always_fail(session: AsyncSession, event: IntegrationEvent) -> None:
        cast(_FakeAsyncSession, session).add_fraud_score(
            {"sourceEventId": event.event_id, "stage": "realtime"}
        )
        raise RuntimeError("persistent dependency outage")

    registry.register("bid.placed", always_fail)
    consumer, channel = _build_consumer(store, registry)

    msg = _FakeIncomingMessage(
        json.dumps(_bid_placed_dict()).encode("utf-8"),
        headers={"x-retry-count": 3},
    )

    asyncio.run(consumer._process_message(cast(AbstractIncomingMessage, msg)))

    assert store.processed_events == set()
    assert store.fraud_scores == []
    assert msg.acked == 1
    assert len(channel.default_exchange.published) == 1
    pub = channel.default_exchange.published[0]
    assert pub["routing_key"] == "queue.ai.events.tp01.dlq"
    assert pub["headers"]["x-retry-count"] == 4
    assert pub["headers"]["x-original-queue"] == "queue.ai.events.tp01"
