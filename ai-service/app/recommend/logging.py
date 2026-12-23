"""Minimal recommendation exposure log, owned by ai_db."""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, Uuid
from sqlalchemy.ext.asyncio import AsyncSession

from app.recommend.cache import RecommendationResult

_LOG = Table(
    "RecommendationLog",
    MetaData(),
    Column("id", Uuid(), primary_key=True),
    Column("requestId", Uuid(), nullable=False),
    Column("userId", Uuid(), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("sourceAuctionId", Uuid()),
    Column("requestedLimit", Integer(), nullable=False),
    Column("source", String(16), nullable=False),
    Column("items", JSON(), nullable=False),
    Column("createdAt", DateTime(timezone=True), nullable=False),
)


async def record_recommendation(
    session: AsyncSession,
    *,
    request_id: UUID,
    user_id: UUID,
    kind: Literal["for_me", "similar"],
    source_auction_id: UUID | None,
    limit: int,
    result: RecommendationResult,
    created_at: datetime,
) -> None:
    """Record only identifiers, scores and context; the caller commits the transaction."""
    await session.execute(
        _LOG.insert().values(
            id=uuid4(),
            requestId=request_id,
            userId=user_id,
            kind=kind,
            sourceAuctionId=source_auction_id,
            requestedLimit=limit,
            source=result.source,
            items=[
                {"auctionId": str(item.auction_id), "score": item.score} for item in result.items
            ],
            createdAt=created_at,
        )
    )
