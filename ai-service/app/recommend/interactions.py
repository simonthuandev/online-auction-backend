"""Recommendation interactions and reproducible, time-decayed user profiles."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.messaging.envelope import IntegrationEvent
from app.projections.repository import normalize_uuid, parse_datetime

WEIGHTS = {"view": 1.0, "watch": 2.0, "bid": 3.0, "won": 5.0}
HALF_LIFE_DAYS = 14.0


async def _lock_user(session: AsyncSession, user_id: UUID) -> None:
    """Serialize profile rebuilds for one user within the current transaction."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:user_id, 0))"),
            {"user_id": str(user_id)},
        )


def decayed_weight(kind: str, occurred_at: datetime, as_of: datetime) -> float:
    days = max(0.0, (as_of - occurred_at).total_seconds() / 86400)
    return float(WEIGHTS[kind] * 0.5 ** (days / HALF_LIFE_DAYS))


def payload_hash(auction_id: UUID, kind: str, occurred_at: datetime) -> str:
    body = [str(auction_id), kind, occurred_at.astimezone(UTC).isoformat()]
    return hashlib.sha256(json.dumps(body, separators=(",", ":")).encode()).hexdigest()


async def rebuild_profile(session: AsyncSession, user_id: UUID, as_of: datetime) -> None:
    """Rebuild at a chosen instant so decay and late category enrichment are reflected."""
    rows = await session.execute(
        text(
            'SELECT i."type", i."occurredAt", a."categoryId", '
            'COALESCE(a."currentPrice", a."startingPrice") AS price '
            'FROM "Interaction" i JOIN "AuctionProjection" a '
            'ON a."auctionId" = i."auctionId" '
            'WHERE i."userId" = :user_id AND i."occurredAt" <= :as_of '
            'AND a."categoryId" IS NOT NULL'
        ),
        {"user_id": str(user_id), "as_of": as_of},
    )
    totals: dict[str, tuple[float, float, float]] = {}
    for kind, occurred_at, category_id, price in rows:
        if occurred_at.tzinfo is None:  # SQLite test databases do not retain timezone.
            occurred_at = occurred_at.replace(tzinfo=UTC)
        category = str(category_id)
        score, price_total, price_weight = totals.get(category, (0.0, 0.0, 0.0))
        weight = decayed_weight(kind, occurred_at, as_of)
        totals[category] = (
            score + weight,
            price_total + (float(price) * weight if price is not None else 0.0),
            price_weight + (weight if price is not None else 0.0),
        )
    await session.execute(
        text('DELETE FROM "UserProfile" WHERE "userId" = :user_id'),
        {"user_id": str(user_id)},
    )
    for category, (score, price_total, price_weight) in totals.items():
        await session.execute(
            text(
                'INSERT INTO "UserProfile" '
                '("userId", "categoryId", "score", "priceMean", "asOf") '
                "VALUES (:user_id, :category_id, :score, :price_mean, :as_of)"
            ),
            {
                "user_id": str(user_id),
                "category_id": category,
                "score": score,
                "price_mean": price_total / price_weight if price_weight else None,
                "as_of": as_of,
            },
        )


async def accept_api_event(
    session: AsyncSession,
    user_id: UUID,
    auction_id: UUID,
    kind: str,
    occurred_at: datetime,
    key: str,
) -> tuple[UUID, bool]:
    """Return (event ID, conflict); the caller owns the database transaction."""
    await _lock_user(session, user_id)
    digest = payload_hash(auction_id, kind, occurred_at)
    existing = await session.execute(
        text(
            'SELECT "payloadHash", "eventId" FROM "InteractionRequest" '
            'WHERE "userId" = :user_id AND "idempotencyKey" = :key'
        ),
        {"user_id": str(user_id), "key": key},
    )
    row = existing.first()
    if row is not None:
        return UUID(str(row.eventId)), row.payloadHash != digest

    event_id = uuid4()
    reserved = await session.execute(
        text(
            'INSERT INTO "InteractionRequest" '
            '("userId", "idempotencyKey", "payloadHash", "eventId") '
            "VALUES (:user_id, :key, :digest, :event_id) "
            'ON CONFLICT DO NOTHING RETURNING "eventId"'
        ),
        {"user_id": str(user_id), "key": key, "digest": digest, "event_id": str(event_id)},
    )
    if reserved.first() is None:
        result = await session.execute(
            text(
                'SELECT "payloadHash", "eventId" FROM "InteractionRequest" '
                'WHERE "userId" = :user_id AND "idempotencyKey" = :key'
            ),
            {"user_id": str(user_id), "key": key},
        )
        row = result.one()
        return UUID(str(row.eventId)), row.payloadHash != digest
    inserted = await session.execute(
        text(
            'INSERT INTO "Interaction" '
            '("eventId", "userId", "auctionId", "type", "occurredAt", "source") '
            "VALUES (:event_id, :user_id, :auction_id, :kind, :occurred_at, 'api') "
            'ON CONFLICT DO NOTHING RETURNING "eventId"'
        ),
        {
            "event_id": str(event_id),
            "user_id": str(user_id),
            "auction_id": str(auction_id),
            "kind": kind,
            "occurred_at": occurred_at,
        },
    )
    if inserted.first() is None and kind == "watch":
        result = await session.execute(
            text(
                'SELECT "eventId" FROM "Interaction" '
                'WHERE "userId" = :user_id AND "auctionId" = :auction_id AND "type" = :kind'
            ),
            {"user_id": str(user_id), "auction_id": str(auction_id), "kind": kind},
        )
        event_id = UUID(str(result.scalar_one()))
        await session.execute(
            text(
                'UPDATE "InteractionRequest" SET "eventId" = :event_id '
                'WHERE "userId" = :user_id AND "idempotencyKey" = :key'
            ),
            {"event_id": str(event_id), "user_id": str(user_id), "key": key},
        )
    await rebuild_profile(session, user_id, datetime.now(UTC))
    return event_id, False


async def accept_broker_event(session: AsyncSession, event: IntegrationEvent) -> None:
    if event.event_name == "bid.placed":
        user_id = normalize_uuid(event.payload.get("newBidderId"))
        occurred_at = parse_datetime(event.payload.get("bidTime"))
        kind = "bid"
    elif event.event_name == "auction.ended":
        winner = event.payload.get("winnerId")
        if winner is None:
            return
        user_id = normalize_uuid(winner)
        occurred_at = parse_datetime(event.payload.get("endedAt"))
        kind = "won"
    else:
        return
    await _lock_user(session, user_id)
    await session.execute(
        text(
            'INSERT INTO "Interaction" '
            '("eventId", "userId", "auctionId", "type", "occurredAt", "source") '
            "VALUES (:event_id, :user_id, :auction_id, :kind, :occurred_at, 'broker') "
            "ON CONFLICT DO NOTHING"
        ),
        {
            "event_id": event.event_id,
            "user_id": str(user_id),
            "auction_id": str(normalize_uuid(event.payload.get("auctionId"))),
            "kind": kind,
            "occurred_at": occurred_at,
        },
    )
    await rebuild_profile(session, user_id, datetime.now(UTC))
