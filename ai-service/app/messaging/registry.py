from collections.abc import Awaitable, Callable
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent
from app.messaging.errors import PermanentMessageError

Callback = Callable[[], Awaitable[None] | None]
EventHandler = Callable[
    [AsyncSession, IntegrationEvent],
    Awaitable[Callback | None],
]


class HandlerRegistry(Protocol):
    def register(self, event_name: str, handler: EventHandler) -> None: ...

    def get(self, event_name: str) -> EventHandler | None: ...


class EventHandlerRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, EventHandler] = {}

    def register(self, event_name: str, handler: EventHandler) -> None:
        self._handlers[event_name] = handler

    def get(self, event_name: str) -> EventHandler | None:
        return self._handlers.get(event_name)

    async def dispatch(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
    ) -> Callback | None:
        handler = self.get(event.event_name)
        if handler is None:
            raise PermanentMessageError("FEATURE_NOT_IMPLEMENTED")
        return await handler(session, event)
