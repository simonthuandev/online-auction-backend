"""Create the transactional outbox table."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0005_outbox_event"
down_revision: str | None = "0004_projection_tables"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "OutboxEvent",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("aggregateId", sa.UUID(), nullable=False),
        sa.Column("aggregateVersion", sa.Integer(), nullable=False),
        sa.Column("exchange", sa.String(length=255), nullable=False),
        sa.Column("routingKey", sa.String(length=255), nullable=False),
        sa.Column(
            "envelope",
            sa.JSON().with_variant(JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "availableAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("leaseUntil", sa.DateTime(timezone=True), nullable=True),
        sa.Column("leaseOwner", sa.String(length=255), nullable=True),
        sa.Column("lastError", sa.String(length=1000), nullable=True),
        sa.Column(
            "createdAt",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("sentAt", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "aggregateId",
            "aggregateVersion",
            name="OutboxEvent_aggregate_version_key",
        ),
        sa.CheckConstraint(
            '"aggregateVersion" >= 1',
            name="OutboxEvent_aggregate_version_check",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING','SENT')",
            name="OutboxEvent_status_check",
        ),
        sa.CheckConstraint("attempts >= 0", name="OutboxEvent_attempts_check"),
    )
    op.create_index(
        "OutboxEvent_status_available_idx",
        "OutboxEvent",
        ["status", "availableAt"],
    )


def downgrade() -> None:
    op.drop_table("OutboxEvent")
