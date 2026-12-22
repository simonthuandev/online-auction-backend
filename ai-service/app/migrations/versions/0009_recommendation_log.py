"""Record the recommendation lists actually returned to callers."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_recommendation_log"
down_revision: str | None = "0008_fraud_case"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "RecommendationLog",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("requestId", sa.UUID(), nullable=False),
        sa.Column("userId", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("sourceAuctionId", sa.UUID(), nullable=True),
        sa.Column("requestedLimit", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("createdAt", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            '"requestedLimit" BETWEEN 1 AND 50', name="RecommendationLog_limit_check"
        ),
        sa.CheckConstraint(
            "(kind = 'for_me' AND \"sourceAuctionId\" IS NULL "
            "AND source IN ('hybrid','cold_start','fallback')) OR "
            "(kind = 'similar' AND \"sourceAuctionId\" IS NOT NULL "
            "AND source IN ('content','fallback'))",
            name="RecommendationLog_kind_source_check",
        ),
    )
    op.create_index("RecommendationLog_user_time_idx", "RecommendationLog", ["userId", "createdAt"])


def downgrade() -> None:
    op.drop_table("RecommendationLog")
