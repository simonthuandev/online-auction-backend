"""Create auction and bid projection tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_projection_tables"
down_revision: str | None = "0002_processed_event"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "AuctionProjection",
        sa.Column("auctionId", sa.UUID(), nullable=False),
        sa.Column("productId", sa.UUID(), nullable=False),
        sa.Column("sellerId", sa.UUID(), nullable=True),
        sa.Column("categoryId", sa.UUID(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("startTime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("endTime", sa.DateTime(timezone=True), nullable=True),
        sa.Column("startingPrice", sa.Numeric(18, 2), nullable=True),
        sa.Column("currentPrice", sa.Numeric(18, 2), nullable=True),
        sa.Column("bidIncrement", sa.Numeric(18, 2), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=True),
        sa.Column("leadingBidderId", sa.UUID(), nullable=True),
        sa.Column("winnerId", sa.UUID(), nullable=True),
        sa.Column("finalPrice", sa.Numeric(18, 2), nullable=True),
        sa.Column("endedAt", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lastAggregateVersion", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("needsEnrichment", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("enrichedAt", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "createdAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updatedAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("auctionId"),
        sa.CheckConstraint(
            "status IN ('INITIALIZING','PENDING','ACTIVE','ENDED','CANCELLED')",
            name="AuctionProjection_status_check",
        ),
        sa.CheckConstraint(
            '"startTime" IS NULL OR "endTime" IS NULL OR "endTime" > "startTime"',
            name="AuctionProjection_time_check",
        ),
        sa.CheckConstraint(
            '"startingPrice" IS NULL OR "startingPrice" >= 0',
            name="AuctionProjection_starting_price_check",
        ),
        sa.CheckConstraint(
            '"currentPrice" IS NULL OR "currentPrice" >= 0',
            name="AuctionProjection_current_price_check",
        ),
        sa.CheckConstraint(
            '"bidIncrement" IS NULL OR "bidIncrement" >= 0',
            name="AuctionProjection_bid_increment_check",
        ),
        sa.CheckConstraint(
            '"finalPrice" IS NULL OR "finalPrice" >= 0',
            name="AuctionProjection_final_price_check",
        ),
    )
    op.create_index(
        "AuctionProjection_needs_enrichment_idx",
        "AuctionProjection",
        ["needsEnrichment", "updatedAt"],
    )
    op.create_index(
        "AuctionProjection_status_end_idx",
        "AuctionProjection",
        ["status", "endTime"],
    )

    op.create_table(
        "BidProjection",
        sa.Column("bidId", sa.UUID(), nullable=False),
        sa.Column("auctionId", sa.UUID(), nullable=False),
        sa.Column("bidderId", sa.UUID(), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("occurredAt", sa.DateTime(timezone=True), nullable=False),
        sa.Column("aggregateVersion", sa.Integer(), nullable=False),
        sa.Column(
            "createdAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("bidId"),
        sa.CheckConstraint("amount >= 0", name="BidProjection_amount_check"),
        sa.CheckConstraint(
            '"aggregateVersion" >= 0',
            name="BidProjection_aggregate_version_check",
        ),
    )
    op.create_index(
        "BidProjection_auction_time_idx",
        "BidProjection",
        ["auctionId", "occurredAt"],
    )
    op.create_index(
        "BidProjection_bidder_time_idx",
        "BidProjection",
        ["bidderId", "occurredAt"],
    )
    op.create_index(
        "BidProjection_auction_version_idx",
        "BidProjection",
        ["auctionId", "aggregateVersion"],
        unique=True,
        postgresql_where=sa.text('"aggregateVersion" > 0'),
        sqlite_where=sa.text('"aggregateVersion" > 0'),
    )


def downgrade() -> None:
    op.drop_table("BidProjection")
    op.drop_table("AuctionProjection")
