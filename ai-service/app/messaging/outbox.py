import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import DEFAULT_EVENT_SCHEMA_DIR
from app.messaging.envelope import IntegrationEvent

OUTBOX_EXCHANGE_BY_EVENT = {
    "fraud.flagged": "ai_exchange",
}
EVENT_SCHEMA_FILES = {
    "fraud.flagged": "fraud.flagged.v1.json",
}


class OutboxValidationError(ValueError):
    pass


def build_fraud_flagged_event(
    *,
    case_id: str,
    auction_id: str,
    bidder_id: str,
    score: float,
    reasons: list[str],
    model_version: str,
    flagged_at: str,
    correlation_id: str | None = None,
    event_id: str | None = None,
) -> IntegrationEvent:
    return IntegrationEvent(
        event_id=event_id or str(uuid4()),
        event_name="fraud.flagged",
        schema_version=1,
        occurred_at=flagged_at,
        producer="ai",
        aggregate_id=case_id,
        aggregate_version=1,
        correlation_id=correlation_id or str(uuid4()),
        payload={
            "caseId": case_id,
            "auctionId": auction_id,
            "bidderId": bidder_id,
            "score": score,
            "reasons": reasons,
            "modelVersion": model_version,
            "flaggedAt": flagged_at,
        },
        demo=None,
    )


def event_to_dict(event: IntegrationEvent) -> dict[str, Any]:
    result: dict[str, Any] = {
        "eventId": event.event_id,
        "eventName": event.event_name,
        "schemaVersion": event.schema_version,
        "occurredAt": event.occurred_at,
        "producer": event.producer,
        "aggregateId": event.aggregate_id,
        "aggregateVersion": event.aggregate_version,
        "correlationId": event.correlation_id,
        "payload": event.payload,
    }
    if event.demo is not None:
        result["demo"] = event.demo
    return result


def validate_event(event: IntegrationEvent, schema_dir: Path) -> None:
    schema_file = EVENT_SCHEMA_FILES.get(event.event_name)
    if schema_file is None:
        raise OutboxValidationError("UNSUPPORTED_EVENT")

    schema_path = schema_dir / schema_file
    try:
        with schema_path.open(encoding="utf-8") as schema_handle:
            schema = json.load(schema_handle)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
        validation_error = next(iter(validator.iter_errors(event_to_dict(event))), None)
    except (OSError, json.JSONDecodeError, SchemaError) as error:
        raise OutboxValidationError("EVENT_SCHEMA_UNAVAILABLE") from error
    except ValidationError as error:
        raise OutboxValidationError("EVENT_SCHEMA_INVALID") from error

    if validation_error is not None:
        raise OutboxValidationError("EVENT_SCHEMA_INVALID") from validation_error


async def enqueue_event(
    session: AsyncSession,
    event: IntegrationEvent,
    *,
    schema_dir: Path = DEFAULT_EVENT_SCHEMA_DIR,
) -> IntegrationEvent:
    validate_event(event, schema_dir)
    exchange = OUTBOX_EXCHANGE_BY_EVENT.get(event.event_name)
    if exchange is None:
        raise OutboxValidationError("UNSUPPORTED_EVENT")

    bind = session.get_bind()
    is_postgres = bind.dialect.name == "postgresql"
    aggregate_id = str(UUID(event.aggregate_id))

    if is_postgres:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:aggregate_id AS TEXT), 0))"),
            {"aggregate_id": aggregate_id},
        )
        version_result = await session.execute(
            text(
                'SELECT COALESCE(MAX("aggregateVersion"), 0) + 1 AS next_version '
                'FROM "OutboxEvent" '
                'WHERE "aggregateId" = CAST(:aggregate_id AS UUID)'
            ),
            {"aggregate_id": aggregate_id},
        )
    else:
        version_result = await session.execute(
            text(
                'SELECT COALESCE(MAX("aggregateVersion"), 0) + 1 AS next_version '
                'FROM "OutboxEvent" '
                'WHERE "aggregateId" = :aggregate_id'
            ),
            {"aggregate_id": aggregate_id},
        )

    next_version = int(version_result.scalar_one())
    envelope = event_to_dict(event)
    envelope["aggregateVersion"] = next_version
    event_id = str(UUID(event.event_id))

    if is_postgres:
        await session.execute(
            text(
                'INSERT INTO "OutboxEvent" '
                '(id,"aggregateId","aggregateVersion",exchange,"routingKey",envelope,status) '
                "VALUES (CAST(:event_id AS UUID), CAST(:aggregate_id AS UUID), "
                ":aggregate_version, :exchange, :routing_key, "
                "CAST(:envelope AS JSONB), 'PENDING')"
            ),
            {
                "event_id": event_id,
                "aggregate_id": aggregate_id,
                "aggregate_version": next_version,
                "exchange": exchange,
                "routing_key": event.event_name,
                "envelope": json.dumps(envelope, separators=(",", ":")),
            },
        )
    else:
        await session.execute(
            text(
                'INSERT INTO "OutboxEvent" '
                '(id,"aggregateId","aggregateVersion",exchange,"routingKey",envelope,status) '
                "VALUES (:event_id, :aggregate_id, :aggregate_version, "
                ":exchange, :routing_key, :envelope, 'PENDING')"
            ),
            {
                "event_id": event_id,
                "aggregate_id": aggregate_id,
                "aggregate_version": next_version,
                "exchange": exchange,
                "routing_key": event.event_name,
                "envelope": json.dumps(envelope, separators=(",", ":")),
            },
        )

    return IntegrationEvent(
        event_id=event_id,
        event_name=event.event_name,
        schema_version=event.schema_version,
        occurred_at=event.occurred_at,
        producer=event.producer,
        aggregate_id=aggregate_id,
        aggregate_version=next_version,
        correlation_id=event.correlation_id,
        payload=event.payload,
        demo=event.demo,
    )
