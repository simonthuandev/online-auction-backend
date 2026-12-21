"""Create FraudCase and record post-auction score metadata."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_fraud_case"
down_revision: str | None = "0007_merge_ai_heads"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

JSONB_TYPE = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()),
    "postgresql",
)


def upgrade() -> None:
    op.add_column("FraudScore", sa.Column("threshold", sa.Float(), nullable=True))
    op.add_column("FraudScore", sa.Column("mode", sa.String(length=16), nullable=True))

    op.create_table(
        "FraudCase",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("fraudScoreId", sa.UUID(), nullable=True),
        sa.Column("auctionId", sa.UUID(), nullable=False),
        sa.Column("bidderId", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="PENDING"),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("reasons", JSONB_TYPE, nullable=False),
        sa.Column("modelVersion", sa.String(length=128), nullable=False),
        sa.Column("flaggedAt", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewedBy", sa.UUID(), nullable=True),
        sa.Column("reviewedAt", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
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
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["fraudScoreId"], ["FraudScore.id"]),
        sa.UniqueConstraint("auctionId", "bidderId", name="FraudCase_auction_bidder_uq"),
        sa.CheckConstraint(
            "status IN ('PENDING','CONFIRMED','DISMISSED')",
            name="FraudCase_status_check",
        ),
        sa.CheckConstraint(
            "score >= 0.0 AND score <= 1.0",
            name="FraudCase_score_check",
        ),
    )
    op.create_index(
        "FraudCase_status_created_idx",
        "FraudCase",
        ["status", "createdAt"],
    )


def downgrade() -> None:
    op.drop_table("FraudCase")
    op.drop_column("FraudScore", "mode")
    op.drop_column("FraudScore", "threshold")
