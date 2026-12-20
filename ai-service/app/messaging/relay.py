import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from aio_pika import DeliveryMode, Message, connect_robust
from aio_pika.abc import (
    AbstractConnection,
    AbstractExchange,
    AbstractRobustChannel,
    AbstractRobustConnection,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings, sqlalchemy_database_url
from app.messaging.topology import declare_ai_exchange

logger = logging.getLogger("ai_service")
BrokerStatus = Literal["ready", "degraded", "disabled", "stopped"]


@dataclass(frozen=True)
class OutboxRow:
    event_id: str
    aggregate_id: str
    aggregate_version: int
    exchange: str
    routing_key: str
    envelope: dict[str, Any]
    attempts: int


def calculate_backoff(attempts: int, minimum_seconds: float, maximum_seconds: float) -> float:
    if attempts <= 0:
        return minimum_seconds
    return float(min(maximum_seconds, minimum_seconds * (2 ** (attempts - 1))))


def order_outbox_rows(rows: list[OutboxRow]) -> list[OutboxRow]:
    return sorted(rows, key=lambda row: (row.aggregate_id, row.aggregate_version))


def _parse_envelope(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    if isinstance(value, str):
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return cast(dict[str, Any], parsed)
    raise ValueError("INVALID_OUTBOX_ENVELOPE")


class OutboxRelay:
    def __init__(
        self,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.settings = settings
        self._engine: AsyncEngine | None = None
        if session_factory is None:
            database_url = sqlalchemy_database_url(settings.ai_database_url)
            self._engine = create_async_engine(
                database_url,
                pool_pre_ping=True,
                connect_args={"connect_timeout": settings.db_connect_timeout_seconds},
            )
            session_factory = async_sessionmaker(self._engine, expire_on_commit=False)
        self._session_factory = session_factory
        self._status: BrokerStatus = "stopped"
        self._task: asyncio.Task[None] | None = None
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractRobustChannel | None = None
        self._exchange: AbstractExchange | None = None
        self._stopping = False

    @property
    def broker_status(self) -> BrokerStatus:
        return self._status

    async def start(self) -> None:
        if not self.settings.ai_outbox_enabled:
            self._status = "disabled"
            return
        self._stopping = False
        self._status = "degraded"
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._connection is not None:
            try:
                await self._connection.close()
            except Exception as error:
                logger.warning(
                    "outbox_broker_close_failed",
                    extra={"reason_type": type(error).__name__},
                )
        if self._engine is not None:
            await self._engine.dispose()
        self._status = "stopped"

    async def _run(self) -> None:
        while not self._stopping:
            try:
                connection = await connect_robust(
                    self.settings.rabbitmq_connection_url,
                    timeout=5,
                    reconnect_interval=2,
                )
                self._connection = connection
                connection.close_callbacks.add(
                    self._on_connection_close,  # type: ignore[arg-type]
                )
                connection.reconnect_callbacks.add(
                    self._on_reconnect,  # type: ignore[arg-type]
                )
                channel = cast(
                    AbstractRobustChannel,
                    await connection.channel(publisher_confirms=True),
                )
                self._channel = channel
                channel.reopen_callbacks.add(
                    self._setup_channel,  # type: ignore[arg-type]
                )
                exchange = await declare_ai_exchange(channel)
                self._exchange = exchange
                self._status = "ready"
                while not self._stopping:
                    await self._poll_and_publish(exchange)
                    await asyncio.sleep(self.settings.ai_outbox_poll_interval_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._status = "degraded"
                logger.warning(
                    "outbox_relay_failed",
                    extra={"reason_type": type(error).__name__},
                )
                await asyncio.sleep(2)

    def _on_connection_close(
        self,
        _connection: AbstractConnection,
        _error: BaseException | None,
    ) -> None:
        self._status = "degraded"

    def _on_reconnect(self, _connection: AbstractRobustConnection) -> None:
        self._status = "ready"

    async def _setup_channel(self, channel: AbstractRobustChannel) -> None:
        self._exchange = await declare_ai_exchange(channel)

    async def _poll_and_publish(self, exchange: AbstractExchange) -> None:
        rows = await self._lease_rows()
        for row in rows:
            try:
                envelope = row.envelope
                await exchange.publish(
                    Message(
                        json.dumps(envelope, separators=(",", ":")).encode("utf-8"),
                        content_type="application/json",
                        delivery_mode=DeliveryMode.PERSISTENT,
                        message_id=row.event_id,
                        correlation_id=str(envelope["correlationId"]),
                    ),
                    routing_key=row.routing_key,
                )
                await self._mark_sent(row)
                logger.info(
                    "outbox_event_sent",
                    extra={
                        "event_id": row.event_id,
                        "event_name": envelope["eventName"],
                        "aggregate_id": row.aggregate_id,
                    },
                )
            except Exception as error:
                await self._mark_failed(row, error)
                logger.warning(
                    "outbox_event_failed",
                    extra={
                        "event_id": row.event_id,
                        "event_name": row.envelope.get("eventName"),
                        "aggregate_id": row.aggregate_id,
                        "reason_type": type(error).__name__,
                    },
                )

    async def _lease_rows(self) -> list[OutboxRow]:
        async with self._session_factory() as session:
            async with session.begin():
                bind = session.get_bind()
                is_postgres = bind.dialect.name == "postgresql"
                lock_clause = "FOR UPDATE SKIP LOCKED" if is_postgres else ""
                result = await session.execute(
                    text(
                        'SELECT o.id AS "event_id", o."aggregateId" AS "aggregate_id", '
                        'o."aggregateVersion" AS "aggregate_version", o.exchange, '
                        'o."routingKey" AS "routing_key", o.envelope, o.attempts '
                        'FROM "OutboxEvent" o '
                        "WHERE o.status = 'PENDING' "
                        'AND o."availableAt" <= CURRENT_TIMESTAMP '
                        'AND (o."leaseUntil" IS NULL OR o."leaseUntil" < CURRENT_TIMESTAMP) '
                        "AND NOT EXISTS ("
                        'SELECT 1 FROM "OutboxEvent" older '
                        'WHERE older."aggregateId" = o."aggregateId" '
                        'AND older."aggregateVersion" < o."aggregateVersion" '
                        "AND older.status <> 'SENT') "
                        'ORDER BY o."aggregateId", o."aggregateVersion" '
                        "LIMIT :batch "
                        f"{lock_clause}"
                    ),
                    {"batch": self.settings.ai_outbox_batch_size},
                )
                rows = [
                    OutboxRow(
                        event_id=str(mapping["event_id"]),
                        aggregate_id=str(mapping["aggregate_id"]),
                        aggregate_version=int(mapping["aggregate_version"]),
                        exchange=str(mapping["exchange"]),
                        routing_key=str(mapping["routing_key"]),
                        envelope=_parse_envelope(mapping["envelope"]),
                        attempts=int(mapping["attempts"]),
                    )
                    for mapping in result.mappings().all()
                ]
                rows = order_outbox_rows(rows)
                lease_until = datetime.now(UTC) + timedelta(
                    seconds=self.settings.ai_outbox_lease_seconds
                )
                for row in rows:
                    await session.execute(
                        text(
                            'UPDATE "OutboxEvent" '
                            'SET "leaseOwner" = :owner, "leaseUntil" = :lease_until '
                            "WHERE id = :event_id "
                            "AND status = 'PENDING' "
                            'AND ("leaseUntil" IS NULL OR "leaseUntil" < CURRENT_TIMESTAMP)'
                        ),
                        {
                            "owner": self.settings.outbox_lease_owner,
                            "lease_until": lease_until,
                            "event_id": row.event_id,
                        },
                    )
        return rows

    async def _mark_sent(self, row: OutboxRow) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        'UPDATE "OutboxEvent" '
                        "SET status = 'SENT', \"sentAt\" = :sent_at, "
                        '"leaseUntil" = NULL, "leaseOwner" = NULL '
                        'WHERE id = :event_id AND "leaseOwner" = :owner'
                    ),
                    {
                        "sent_at": datetime.now(UTC),
                        "event_id": row.event_id,
                        "owner": self.settings.outbox_lease_owner,
                    },
                )

    async def _mark_failed(self, row: OutboxRow, error: Exception) -> None:
        attempts = row.attempts + 1
        backoff = calculate_backoff(
            attempts,
            self.settings.ai_outbox_backoff_min_seconds,
            self.settings.ai_outbox_backoff_max_seconds,
        )
        available_at = datetime.now(UTC) + timedelta(seconds=backoff)
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    text(
                        'UPDATE "OutboxEvent" '
                        'SET attempts = attempts + 1, "lastError" = :last_error, '
                        '"availableAt" = :available_at, '
                        '"leaseUntil" = NULL, "leaseOwner" = NULL '
                        'WHERE id = :event_id AND "leaseOwner" = :owner'
                    ),
                    {
                        "last_error": type(error).__name__,
                        "available_at": available_at,
                        "event_id": row.event_id,
                        "owner": self.settings.outbox_lease_owner,
                    },
                )
