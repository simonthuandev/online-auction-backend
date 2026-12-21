from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, Boolean, DateTime, Float, String, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from app.projections.models import Base

JSONB_TYPE = JSON().with_variant(
    postgresql.JSONB(astext_type=Text()),
    "postgresql",
)


class FraudScore(Base):
    __tablename__ = "FraudScore"

    id: Mapped[UUID] = mapped_column("id", Uuid(as_uuid=True), primary_key=True)
    source_event_id: Mapped[UUID] = mapped_column("sourceEventId", Uuid(as_uuid=True))
    auction_id: Mapped[UUID] = mapped_column("auctionId", Uuid(as_uuid=True))
    bidder_id: Mapped[UUID] = mapped_column("bidderId", Uuid(as_uuid=True))
    stage: Mapped[str] = mapped_column("stage", String(16))
    score: Mapped[float] = mapped_column("score", Float)
    flagged: Mapped[bool] = mapped_column("flagged", Boolean, default=False)
    reasons: Mapped[list[str]] = mapped_column("reasons", JSONB_TYPE)
    features: Mapped[dict[str, float | None]] = mapped_column("features", JSONB_TYPE)
    model_version: Mapped[str] = mapped_column("modelVersion", String(128))
    threshold: Mapped[float | None] = mapped_column("threshold", Float)
    mode: Mapped[str | None] = mapped_column("mode", String(16))
    scored_at: Mapped[datetime] = mapped_column("scoredAt", DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column("createdAt", DateTime(timezone=True))


class FraudCase(Base):
    __tablename__ = "FraudCase"

    id: Mapped[UUID] = mapped_column("id", Uuid(as_uuid=True), primary_key=True)
    fraud_score_id: Mapped[UUID | None] = mapped_column(
        "fraudScoreId",
        Uuid(as_uuid=True),
    )
    auction_id: Mapped[UUID] = mapped_column("auctionId", Uuid(as_uuid=True))
    bidder_id: Mapped[UUID] = mapped_column("bidderId", Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column("status", String(16))
    score: Mapped[float] = mapped_column("score", Float)
    reasons: Mapped[list[str]] = mapped_column("reasons", JSONB_TYPE)
    model_version: Mapped[str] = mapped_column("modelVersion", String(128))
    flagged_at: Mapped[datetime] = mapped_column(
        "flaggedAt",
        DateTime(timezone=True),
    )
    reviewed_by: Mapped[UUID | None] = mapped_column(
        "reviewedBy",
        Uuid(as_uuid=True),
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        "reviewedAt",
        DateTime(timezone=True),
    )
    note: Mapped[str | None] = mapped_column("note", String(500))
    created_at: Mapped[datetime] = mapped_column(
        "createdAt",
        DateTime(timezone=True),
    )
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt",
        DateTime(timezone=True),
    )
