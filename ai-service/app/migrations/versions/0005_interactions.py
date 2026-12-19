"""Store recommendation interactions and user profiles."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_interactions"
down_revision: str | None = "0004_projection_tables"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "Interaction",
        sa.Column("eventId", sa.UUID(), primary_key=True),
        sa.Column("userId", sa.UUID(), nullable=False),
        sa.Column("auctionId", sa.UUID(), nullable=False),
        sa.Column("type", sa.String(8), nullable=False),
        sa.Column("occurredAt", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.CheckConstraint("type IN ('view','watch','bid','won')"),
        sa.CheckConstraint("source IN ('api','broker')"),
    )
    op.create_index("Interaction_user_time_idx", "Interaction", ["userId", "occurredAt"])
    op.create_index(
        "Interaction_watch_once_idx",
        "Interaction",
        ["userId", "auctionId"],
        unique=True,
        postgresql_where=sa.text("type = 'watch'"),
        sqlite_where=sa.text("type = 'watch'"),
    )
    op.create_table(
        "InteractionRequest",
        sa.Column("userId", sa.UUID(), nullable=False),
        sa.Column("idempotencyKey", sa.String(128), nullable=False),
        sa.Column("payloadHash", sa.String(64), nullable=False),
        sa.Column("eventId", sa.UUID(), nullable=False),
        sa.PrimaryKeyConstraint("userId", "idempotencyKey"),
    )
    op.create_table(
        "UserProfile",
        sa.Column("userId", sa.UUID(), nullable=False),
        sa.Column("categoryId", sa.UUID(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("priceMean", sa.Float(), nullable=True),
        sa.Column("asOf", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("userId", "categoryId"),
    )


def downgrade() -> None:
    op.drop_table("UserProfile")
    op.drop_table("InteractionRequest")
    op.drop_table("Interaction")
