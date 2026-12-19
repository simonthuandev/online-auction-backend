import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry

logger = logging.getLogger("ai_service")


async def _temporary_log_handler(
    _session: AsyncSession,
    event: IntegrationEvent,
) -> None:
    logger.info(
        "temporary_event_handler; TODO P04/F15/F17",
        extra={
            "event_id": event.event_id,
            "event_name": event.event_name,
            "correlation_id": event.correlation_id,
        },
    )


def register_temporary_handlers(registry: EventHandlerRegistry) -> None:
    for event_name in ("auction.started", "bid.placed", "auction.ended"):
        registry.register(event_name, _temporary_log_handler)
