from pathlib import Path
from uuid import uuid4

import pytest

from app.messaging.outbox import (
    OutboxValidationError,
    build_fraud_flagged_event,
    event_to_dict,
    validate_event,
)
from app.messaging.relay import OutboxRow, calculate_backoff, order_outbox_rows

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "contracts" / "events"


def valid_event():
    return build_fraud_flagged_event(
        case_id="00000000-0000-4000-8000-000000000005",
        auction_id="00000000-0000-4000-8000-000000000001",
        bidder_id="00000000-0000-4000-8000-000000000004",
        score=0.82,
        reasons=["bid_interval"],
        model_version="rules-v1",
        flagged_at="2026-01-01T10:00:00Z",
        correlation_id="00000000-0000-4000-8000-000000000006",
        event_id="00000000-0000-4000-8000-000000000007",
    )


def test_fraud_event_builder_preserves_event_and_correlation_ids() -> None:
    event = valid_event()
    envelope = event_to_dict(event)

    assert envelope["eventId"] == "00000000-0000-4000-8000-000000000007"
    assert envelope["correlationId"] == "00000000-0000-4000-8000-000000000006"
    assert envelope["aggregateId"] == "00000000-0000-4000-8000-000000000005"
    assert envelope["aggregateVersion"] == 1
    assert envelope["producer"] == "ai"


def test_fraud_event_payload_matches_contract_schema() -> None:
    validate_event(valid_event(), SCHEMA_DIR)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda event: event.payload.update({"score": 1.01}),
        lambda event: event.payload.update({"caseId": "not-a-uuid"}),
        lambda event: event.payload.pop("auctionId"),
        lambda event: event.payload.update({"reasons": []}),
    ],
)
def test_fraud_event_payload_rejects_invalid_contract_fields(mutate) -> None:
    event = valid_event()
    mutate(event)

    with pytest.raises(OutboxValidationError, match="EVENT_SCHEMA_INVALID"):
        validate_event(event, SCHEMA_DIR)


def test_backoff_is_exponential_and_capped() -> None:
    assert calculate_backoff(1, 1, 60) == 1
    assert calculate_backoff(4, 1, 60) == 8
    assert calculate_backoff(10, 1, 60) == 60


def test_rows_are_ordered_by_aggregate_and_version() -> None:
    rows = [
        OutboxRow(
            event_id=str(uuid4()),
            aggregate_id="aggregate-b",
            aggregate_version=1,
            exchange="ai_exchange",
            routing_key="fraud.flagged",
            envelope={},
            attempts=0,
        ),
        OutboxRow(
            event_id=str(uuid4()),
            aggregate_id="aggregate-a",
            aggregate_version=2,
            exchange="ai_exchange",
            routing_key="fraud.flagged",
            envelope={},
            attempts=0,
        ),
        OutboxRow(
            event_id=str(uuid4()),
            aggregate_id="aggregate-a",
            aggregate_version=1,
            exchange="ai_exchange",
            routing_key="fraud.flagged",
            envelope={},
            attempts=0,
        ),
    ]

    ordered = order_outbox_rows(rows)

    assert [(row.aggregate_id, row.aggregate_version) for row in ordered] == [
        ("aggregate-a", 1),
        ("aggregate-a", 2),
        ("aggregate-b", 1),
    ]
