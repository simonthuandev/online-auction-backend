"""Create FraudScore table for realtime and post-auction fraud scoring."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_fraud_score"
down_revision: str | None = "0005_interactions"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

JSONB_TYPE = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()),
    "postgresql",
)


def upgrade() -> None:
    op.create_table(
        "FraudScore",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("sourceEventId", sa.UUID(), nullable=False),
        sa.Column("auctionId", sa.UUID(), nullable=False),
        sa.Column("bidderId", sa.UUID(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("flagged", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reasons", JSONB_TYPE, nullable=False),
        sa.Column("features", JSONB_TYPE, nullable=False),
        sa.Column("modelVersion", sa.String(length=128), nullable=False),
        sa.Column("scoredAt", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "createdAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "sourceEventId",
            "bidderId",
            "stage",
            name="FraudScore_event_bidder_stage_uq",
        ),
        sa.CheckConstraint(
            "stage IN ('realtime','post_auction')",
            name="FraudScore_stage_check",
        ),
        sa.CheckConstraint(
            "score >= 0.0 AND score <= 1.0",
            name="FraudScore_score_check",
        ),
    )
    op.create_index(
        "FraudScore_realtime_event_uq",
        "FraudScore",
        ["sourceEventId"],
        unique=True,
        postgresql_where=sa.text("stage = 'realtime'"),
        sqlite_where=sa.text("stage = 'realtime'"),
    )
    op.create_index(
        "FraudScore_auction_bidder_time_idx",
        "FraudScore",
        ["auctionId", "bidderId", "scoredAt"],
    )
    op.create_index(
        "FraudScore_auction_stage_idx",
        "FraudScore",
        ["auctionId", "stage", "createdAt"],
    )


def downgrade() -> None:
    op.drop_table("FraudScore")
