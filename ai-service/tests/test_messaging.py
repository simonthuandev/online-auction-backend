import asyncio
import json
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent, parse_event
from app.messaging.errors import MalformedJsonError, PermanentMessageError
from app.messaging.registry import EventHandlerRegistry
from app.messaging.retry import decide_retry, retry_count_from_headers
from app.projections.handlers import register_projection_handlers

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


def valid_event() -> dict[str, object]:
    return {
        "eventId": str(uuid4()),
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
            "productTitle": "Test auction",
            "newBidderId": str(uuid4()),
            "previousBidderId": None,
            "currentPrice": "100000",
            "currency": "VND",
            "bidTime": "2026-10-25T00:00:00.000Z",
        },
    }


def parse(event: dict[str, object], *, allow_demo: bool = False) -> IntegrationEvent:
    return parse_event(
        json.dumps(event).encode("utf-8"),
        SCHEMA_DIR,
        allow_demo=allow_demo,
    )


def test_parse_valid_event_uses_contract_schema() -> None:
    event = parse(valid_event())

    assert event.event_name == "bid.placed"
    assert event.payload["currency"] == "VND"
    assert event.demo is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda event: event.pop("eventId"),
        lambda event: event.update({"producer": "payment"}),
        lambda event: event.update({"schemaVersion": 2}),
        lambda event: event["payload"].update({"currentPrice": "not-money"}),
    ],
)
def test_parse_rejects_missing_or_invalid_contract_fields(mutate) -> None:
    event = valid_event()
    mutate(event)

    with pytest.raises(PermanentMessageError):
        parse(event)


def test_parse_rejects_demo_in_production_mode() -> None:
    event = valid_event()
    event["demo"] = {"runId": str(uuid4())}

    with pytest.raises(PermanentMessageError, match="DEMO_DISABLED"):
        parse(event, allow_demo=False)


def test_parse_accepts_demo_in_dev_test_mode() -> None:
    event = valid_event()
    event["demo"] = {"runId": str(uuid4())}

    parsed = parse(event, allow_demo=True)

    assert parsed.demo == event["demo"]


def test_malformed_json_preserves_raw_utf8_diagnostic() -> None:
    raw = b'{"eventName":"bid.placed",'

    with pytest.raises(MalformedJsonError) as error:
        parse_event(raw, SCHEMA_DIR, allow_demo=False)

    assert error.value.raw_text == raw.decode("utf-8")


def test_retry_count_uses_platform_header() -> None:
    assert retry_count_from_headers({"x-retry-count": "2"}) == 2
    assert retry_count_from_headers({"x-retry-count": "bad"}) == 0


def test_retry_decision_distinguishes_permanent_and_temporary_errors() -> None:
    permanent = decide_retry(
        PermanentMessageError("bad"),
        0,
        max_retries=3,
    )
    transient = decide_retry(RuntimeError("temporary"), 2, max_retries=3)
    exhausted = decide_retry(RuntimeError("temporary"), 3, max_retries=3)

    assert permanent.target == "dlq"
    assert transient.target == "retry"
    assert transient.next_retry_count == 3
    assert exhausted.target == "dlq"


def test_registry_dispatches_registered_handler() -> None:
    registry = EventHandlerRegistry()
    calls: list[str] = []

    async def handler(
        _session: AsyncSession,
        event: IntegrationEvent,
    ) -> None:
        calls.append(event.event_name)

    registry.register("bid.placed", handler)
    event = parse(valid_event())
    asyncio.run(registry.dispatch(cast(AsyncSession, object()), event))

    assert calls == ["bid.placed"]


def test_registry_rejects_missing_handler() -> None:
    registry = EventHandlerRegistry()
    event = parse(valid_event())

    with pytest.raises(PermanentMessageError, match="FEATURE_NOT_IMPLEMENTED"):
        asyncio.run(registry.dispatch(cast(AsyncSession, object()), event))


def test_projection_handlers_are_registered_for_ai_event_names() -> None:
    registry = EventHandlerRegistry()
    register_projection_handlers(registry)

    for event_name in ("auction.started", "bid.placed", "auction.ended"):
        assert registry.get(event_name) is not None


def test_registry_dispatches_handlers_in_registration_order() -> None:
    registry = EventHandlerRegistry()
    calls: list[str] = []

    async def first(
        _session: AsyncSession,
        _event: IntegrationEvent,
    ) -> None:
        calls.append("first")

    async def second(
        _session: AsyncSession,
        _event: IntegrationEvent,
    ) -> None:
        calls.append("second")

    registry.register("bid.placed", first)
    registry.register("bid.placed", second)
    asyncio.run(
        registry.dispatch(
            cast(AsyncSession, object()),
            parse(valid_event()),
        )
    )

    assert calls == ["first", "second"]
