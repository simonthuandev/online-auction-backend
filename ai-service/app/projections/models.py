from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Integer, Numeric, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import Uuid


class Base(DeclarativeBase):
    pass


class AuctionProjection(Base):
    __tablename__ = "AuctionProjection"

    auction_id: Mapped[UUID] = mapped_column(
        "auctionId",
        Uuid(as_uuid=True),
        primary_key=True,
    )
    product_id: Mapped[UUID] = mapped_column("productId", Uuid(as_uuid=True))
    seller_id: Mapped[UUID | None] = mapped_column("sellerId", Uuid(as_uuid=True))
    category_id: Mapped[UUID | None] = mapped_column("categoryId", Uuid(as_uuid=True))
    status: Mapped[str] = mapped_column("status", String(16))
    start_time: Mapped[datetime | None] = mapped_column(
        "startTime",
        DateTime(timezone=True),
    )
    end_time: Mapped[datetime | None] = mapped_column(
        "endTime",
        DateTime(timezone=True),
    )
    starting_price: Mapped[Decimal | None] = mapped_column(
        "startingPrice",
        Numeric(18, 2),
    )
    current_price: Mapped[Decimal | None] = mapped_column(
        "currentPrice",
        Numeric(18, 2),
    )
    bid_increment: Mapped[Decimal | None] = mapped_column(
        "bidIncrement",
        Numeric(18, 2),
    )
    currency: Mapped[str | None] = mapped_column("currency", String(8))
    leading_bidder_id: Mapped[UUID | None] = mapped_column(
        "leadingBidderId",
        Uuid(as_uuid=True),
    )
    winner_id: Mapped[UUID | None] = mapped_column("winnerId", Uuid(as_uuid=True))
    final_price: Mapped[Decimal | None] = mapped_column(
        "finalPrice",
        Numeric(18, 2),
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        "endedAt",
        DateTime(timezone=True),
    )
    last_aggregate_version: Mapped[int] = mapped_column(
        "lastAggregateVersion",
        Integer,
        default=0,
    )
    needs_enrichment: Mapped[bool] = mapped_column(
        "needsEnrichment",
        Boolean,
        default=True,
    )
    enriched_at: Mapped[datetime | None] = mapped_column(
        "enrichedAt",
        DateTime(timezone=True),
    )
    created_at: Mapped[datetime] = mapped_column(
        "createdAt",
        DateTime(timezone=True),
    )
    updated_at: Mapped[datetime] = mapped_column(
        "updatedAt",
        DateTime(timezone=True),
    )


class BidProjection(Base):
    __tablename__ = "BidProjection"

    bid_id: Mapped[UUID] = mapped_column("bidId", Uuid(as_uuid=True), primary_key=True)
    auction_id: Mapped[UUID] = mapped_column("auctionId", Uuid(as_uuid=True))
    bidder_id: Mapped[UUID] = mapped_column("bidderId", Uuid(as_uuid=True))
    amount: Mapped[Decimal] = mapped_column("amount", Numeric(18, 2))
    occurred_at: Mapped[datetime] = mapped_column(
        "occurredAt",
        DateTime(timezone=True),
    )
    aggregate_version: Mapped[int] = mapped_column("aggregateVersion", Integer)
    created_at: Mapped[datetime] = mapped_column(
        "createdAt",
        DateTime(timezone=True),
    )
