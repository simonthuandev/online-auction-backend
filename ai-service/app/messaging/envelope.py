import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError

from app.messaging.errors import MalformedJsonError, PermanentMessageError

EVENT_SCHEMA_FILES = {
    "auction.started": "auction.started.v1.json",
    "bid.placed": "bid.placed.v1.json",
    "auction.ended": "auction.ended.v1.json",
}


@dataclass(frozen=True)
class IntegrationEvent:
    event_id: str
    event_name: str
    schema_version: int
    occurred_at: str
    producer: str
    aggregate_id: str
    aggregate_version: int
    correlation_id: str
    payload: dict[str, Any]
    demo: dict[str, Any] | None


def parse_event(
    raw: bytes,
    schema_dir: Path,
    *,
    allow_demo: bool,
) -> IntegrationEvent:
    raw_text = raw.decode("utf-8", errors="replace")
    try:
        event = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise MalformedJsonError(raw_text) from error

    if not isinstance(event, dict):
        raise PermanentMessageError("EVENT_NOT_OBJECT")

    event_name = event.get("eventName")
    if not isinstance(event_name, str):
        raise PermanentMessageError("EVENT_NAME_MISSING")
    schema_file = EVENT_SCHEMA_FILES.get(event_name)
    if schema_file is None:
        raise PermanentMessageError("UNSUPPORTED_EVENT")

    schema_version = event.get("schemaVersion")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != 1
    ):
        raise PermanentMessageError("UNSUPPORTED_SCHEMA_VERSION")

    if event.get("producer") != "auction":
        raise PermanentMessageError("UNEXPECTED_PRODUCER")

    if event.get("demo") is not None and not allow_demo:
        raise PermanentMessageError("DEMO_DISABLED")

    schema_path = schema_dir / schema_file
    try:
        with schema_path.open(encoding="utf-8") as schema_file_handle:
            schema = json.load(schema_file_handle)
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, format_checker=FormatChecker())
    except (OSError, json.JSONDecodeError, SchemaError) as error:
        raise PermanentMessageError("EVENT_SCHEMA_UNAVAILABLE") from error

    try:
        validation_error = next(
            iter(validator.iter_errors(event)),
            None,
        )
    except ValidationError as error:
        raise PermanentMessageError("EVENT_SCHEMA_INVALID") from error
    if validation_error is not None:
        raise PermanentMessageError("EVENT_SCHEMA_INVALID") from validation_error

    return IntegrationEvent(
        event_id=event["eventId"],
        event_name=event_name,
        schema_version=schema_version,
        occurred_at=event["occurredAt"],
        producer=event["producer"],
        aggregate_id=event["aggregateId"],
        aggregate_version=event["aggregateVersion"],
        correlation_id=event["correlationId"],
        payload=event["payload"],
        demo=event.get("demo"),
    )
