from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.recommend.interactions import decayed_weight, payload_hash


def test_weights_decay_by_half_after_fourteen_days() -> None:
    now = datetime(2026, 1, 15, tzinfo=UTC)
    then = now - timedelta(days=14)
    assert [decayed_weight(kind, then, now) for kind in ("view", "watch", "bid", "won")] == [
        0.5,
        1.0,
        1.5,
        2.5,
    ]


def test_payload_hash_normalizes_timezone() -> None:
    from datetime import timezone

    auction_id = UUID("10000000-0000-4000-8000-000000000001")
    utc = datetime(2026, 1, 1, tzinfo=UTC)
    offset = utc.astimezone(timezone(timedelta(hours=7)))
    assert payload_hash(auction_id, "view", utc) == payload_hash(auction_id, "view", offset)


def test_event_api_rejects_invalid_input_before_database(
    settings: Settings, key_pair: tuple[str, str, object]
) -> None:
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": "10000000-0000-4000-8000-000000000003",
            "role": "USER",
            "type": "access",
            "iss": "online-auction",
            "aud": "online-auction-api",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        key_pair[0],
        algorithm="RS256",
    )
    body = {
        "auctionId": "10000000-0000-4000-8000-000000000001",
        "type": "view",
        "occurredAt": now.isoformat(),
    }
    with TestClient(create_app(lambda: settings)) as client:
        assert client.post("/api/events", json=body).status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert client.post("/api/events", json=body, headers=headers).status_code == 400
        headers["Idempotency-Key"] = "key-1"
        assert (
            client.post("/api/events", json={**body, "type": "bid"}, headers=headers).status_code
            == 400
        )
        assert (
            client.post(
                "/api/events",
                json={**body, "occurredAt": (now + timedelta(minutes=6)).isoformat()},
                headers=headers,
            ).status_code
            == 400
        )
