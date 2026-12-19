import asyncio
import inspect
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from typing import Literal, cast
from uuid import UUID, uuid4

from aio_pika import DeliveryMode, Message, connect_robust
from aio_pika.abc import (
    AbstractConnection,
    AbstractIncomingMessage,
    AbstractQueue,
    AbstractRobustChannel,
    AbstractRobustConnection,
    HeadersType,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings, sqlalchemy_database_url
from app.messaging.envelope import IntegrationEvent, parse_event
from app.messaging.errors import MalformedJsonError, PermanentMessageError
from app.messaging.registry import EventHandlerRegistry
from app.messaging.retry import decide_retry, retry_count_from_headers
from app.messaging.topology import declare_topology

logger = logging.getLogger("ai_service")
BrokerStatus = Literal["ready", "degraded", "disabled", "stopped"]
Callback = Callable[[], Awaitable[None] | None]

# Psycopg async mode cannot run on Windows' default Proactor event loop.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


class RabbitMQConsumer:
    def __init__(
        self,
        settings: Settings,
        registry: EventHandlerRegistry,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self._engine: AsyncEngine | None = None
        if session_factory is None:
            database_url = sqlalchemy_database_url(settings.ai_database_url)
            self._engine = create_async_engine(
                database_url,
                pool_pre_ping=True,
                connect_args={
                    "connect_timeout": settings.db_connect_timeout_seconds,
                },
            )
            session_factory = async_sessionmaker(
                self._engine,
                expire_on_commit=False,
            )
        self._session_factory = session_factory
        self._status: BrokerStatus = "stopped"
        self._task: asyncio.Task[None] | None = None
        self._connection: AbstractRobustConnection | None = None
        self._channel: AbstractRobustChannel | None = None
        self._queue: AbstractQueue | None = None
        self._consumer_tag: str | None = None
        self._active: set[asyncio.Task[None]] = set()
        self._stopping = False

    @property
    def broker_status(self) -> BrokerStatus:
        return self._status

    async def start(self) -> None:
        if not self.settings.ai_consumer_enabled:
            self._status = "disabled"
            return
        self._stopping = False
        self._status = "degraded"
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self._queue is not None and self._consumer_tag is not None:
            try:
                await self._queue.cancel(self._consumer_tag)
            except Exception as error:
                logger.warning(
                    "consumer_cancel_failed",
                    extra={"reason_type": type(error).__name__},
                )

        if self._active:
            _, pending = await asyncio.wait(self._active, timeout=5)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        if self._connection is not None:
            try:
                await self._connection.close()
            except Exception as error:
                logger.warning(
                    "broker_close_failed",
                    extra={"reason_type": type(error).__name__},
                )

        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        if self._engine is not None:
            await self._engine.dispose()
        self._status = "stopped"

    async def _run(self) -> None:
        while not self._stopping:
            connection: AbstractRobustConnection | None = None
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
                connection.reconnect_callbacks.add(self._on_reconnect)  # type: ignore[arg-type]
                channel = cast(
                    AbstractRobustChannel,
                    await connection.channel(),
                )
                self._channel = channel
                channel.reopen_callbacks.add(self._setup_channel)  # type: ignore[arg-type]
                queue = await declare_topology(channel, self.settings)
                self._queue = queue
                self._consumer_tag = await queue.consume(
                    self._on_message,
                    no_ack=False,
                )
                self._status = "ready"
                await connection.closed()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._status = "degraded"
                logger.warning(
                    "rabbitmq_consumer_connection_failed",
                    extra={"reason_type": type(error).__name__},
                )
                if connection is not None:
                    try:
                        await connection.close()
                    except Exception as close_error:
                        logger.warning(
                            "rabbitmq_consumer_close_failed",
                            extra={"reason_type": type(close_error).__name__},
                        )
                await asyncio.sleep(2)

    async def _setup_channel(
        self,
        channel: AbstractRobustChannel,
    ) -> None:
        self._queue = await declare_topology(channel, self.settings)

    async def _on_reconnect(
        self,
        _connection: AbstractRobustConnection,
    ) -> None:
        self._status = "ready"

    async def _on_connection_close(
        self,
        _connection: AbstractConnection,
        _error: BaseException | None,
    ) -> None:
        self._status = "degraded"

    async def _on_message(self, message: AbstractIncomingMessage) -> None:
        task = asyncio.create_task(self._process_message(message))
        self._active.add(task)
        try:
            await task
        finally:
            self._active.discard(task)

    async def _process_message(self, message: AbstractIncomingMessage) -> None:
        retry_count = retry_count_from_headers(message.headers)
        event: IntegrationEvent | None = None
        try:
            event = parse_event(
                message.body,
                self.settings.ai_event_schema_dir,
                allow_demo=self.settings.allow_demo_events,
            )
            await self._handle_event(event)
            await message.ack()
            logger.info(
                "event_processed",
                extra={
                    "event_id": event.event_id,
                    "event_name": event.event_name,
                    "correlation_id": event.correlation_id,
                },
            )
        except MalformedJsonError as error:
            logger.warning(
                "malformed_event_delivery",
                extra={
                    "reason_type": type(error).__name__,
                    "target": self.settings.ai_consumer_queue + ".dlq",
                },
            )
            await self._confirm_and_ack(
                message,
                body=json.dumps(
                    {"malformed": error.raw_text},
                    ensure_ascii=False,
                ).encode("utf-8"),
                target=self.settings.ai_consumer_queue + ".dlq",
                headers={"x-original-queue": self.settings.ai_consumer_queue},
            )
        except Exception as error:
            decision = decide_retry(
                error,
                retry_count,
                max_retries=self.settings.ai_consumer_retry_count,
            )
            target = (
                self.settings.ai_consumer_queue + ".retry"
                if decision.target == "retry"
                else self.settings.ai_consumer_queue + ".dlq"
            )
            await self._confirm_and_ack(
                message,
                body=message.body,
                target=target,
                headers={
                    "x-retry-count": decision.next_retry_count,
                    "x-original-queue": self.settings.ai_consumer_queue,
                },
            )
            extra = {
                "reason_type": type(error).__name__,
                "retry_count": retry_count,
                "target": target,
            }
            if event is not None:
                extra.update(
                    {
                        "event_id": event.event_id,
                        "event_name": event.event_name,
                        "correlation_id": event.correlation_id,
                    },
                )
            logger.warning("event_delivery_failed", extra=extra)

    async def _handle_event(self, event: IntegrationEvent) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                result = await session.execute(
                    text(
                        'INSERT INTO "ProcessedEvent" '
                        '("consumerName","eventId") '
                        "VALUES (:consumer_name, CAST(:event_id AS UUID)) "
                        'ON CONFLICT ("consumerName","eventId") '
                        'DO NOTHING RETURNING "eventId"',
                    ),
                    {
                        "consumer_name": self.settings.ai_consumer_queue,
                        "event_id": str(UUID(event.event_id)),
                    },
                )
                if result.first() is None:
                    return
                callback = await self.registry.dispatch(session, event)

            if callback is not None:
                await self._run_callback(callback, event)

    async def _run_callback(
        self,
        callback: Callback,
        event: IntegrationEvent,
    ) -> None:
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except Exception as error:
            logger.warning(
                "post_commit_callback_failed",
                extra={
                    "event_id": event.event_id,
                    "event_name": event.event_name,
                    "correlation_id": event.correlation_id,
                    "reason_type": type(error).__name__,
                },
            )

    async def _confirm_and_ack(
        self,
        message: AbstractIncomingMessage,
        *,
        body: bytes,
        target: str,
        headers: HeadersType,
    ) -> None:
        try:
            if self._channel is None:
                raise PermanentMessageError("BROKER_CHANNEL_UNAVAILABLE")
            await self._channel.default_exchange.publish(
                Message(
                    body,
                    headers=headers,
                    content_type="application/json",
                    delivery_mode=DeliveryMode.PERSISTENT,
                    correlation_id=message.correlation_id,
                    message_id=str(uuid4()),
                ),
                routing_key=target,
            )
            await message.ack()
        except Exception as error:
            logger.warning(
                "confirmed_delivery_failed",
                extra={
                    "target": target,
                    "reason_type": type(error).__name__,
                },
            )
            try:
                await message.reject(requeue=True)
            except Exception as reject_error:
                logger.warning(
                    "message_requeue_failed",
                    extra={"reason_type": type(reject_error).__name__},
                )
