import inspect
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

    def get_all(self, event_name: str) -> list[EventHandler]: ...


class EventHandlerRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = {}

    def register(self, event_name: str, handler: EventHandler) -> None:
        self._handlers.setdefault(event_name, []).append(handler)

    def get(self, event_name: str) -> EventHandler | None:
        handlers = self.get_all(event_name)
        return handlers[0] if handlers else None

    def get_all(self, event_name: str) -> list[EventHandler]:
        return list(self._handlers.get(event_name, []))

    async def dispatch(
        self,
        session: AsyncSession,
        event: IntegrationEvent,
    ) -> Callback | None:
        handlers = self.get_all(event.event_name)
        if not handlers:
            raise PermanentMessageError("FEATURE_NOT_IMPLEMENTED")

        callbacks: list[Callback] = []
        for handler in handlers:
            callback = await handler(session, event)
            if callback is not None:
                callbacks.append(callback)

        if not callbacks:
            return None

        async def combined_callback() -> None:
            for callback in callbacks:
                result = callback()
                if inspect.isawaitable(result):
                    await result

        return combined_callback
