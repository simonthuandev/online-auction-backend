from aio_pika import ExchangeType
from aio_pika.abc import AbstractExchange, AbstractQueue, AbstractRobustChannel

from app.config import Settings


async def declare_topology(
    channel: AbstractRobustChannel,
    settings: Settings,
) -> AbstractQueue:
    await channel.set_qos(prefetch_count=settings.ai_consumer_prefetch)
    exchange = await channel.declare_exchange(
        settings.ai_consumer_exchange,
        ExchangeType.TOPIC,
        durable=True,
    )
    main_queue = await channel.declare_queue(
        settings.ai_consumer_queue,
        durable=True,
    )
    await channel.declare_queue(
        settings.ai_consumer_queue + ".retry",
        durable=True,
        arguments={
            "x-message-ttl": settings.ai_consumer_retry_ttl_ms,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": settings.ai_consumer_queue,
        },
    )
    await channel.declare_queue(
        settings.ai_consumer_queue + ".dlq",
        durable=True,
    )
    for routing_key in settings.ai_consumer_routing_keys:
        await main_queue.bind(exchange, routing_key=routing_key)
    return main_queue


async def declare_ai_exchange(
    channel: AbstractRobustChannel,
) -> AbstractExchange:
    return await channel.declare_exchange(
        "ai_exchange",
        ExchangeType.TOPIC,
        durable=True,
    )
