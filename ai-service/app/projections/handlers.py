from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent
from app.messaging.registry import EventHandlerRegistry
from app.projections.repository import ProjectionRepository
from app.recommend.interactions import accept_broker_event


async def projection_event_handler(
    session: AsyncSession,
    event: IntegrationEvent,
) -> None:
    await ProjectionRepository().apply_event(session, event)
    await accept_broker_event(session, event)


def register_projection_handlers(registry: EventHandlerRegistry) -> None:
    for event_name in ("auction.started", "bid.placed", "auction.ended"):
        registry.register(event_name, projection_event_handler)
