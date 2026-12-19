"""Create the AI consumer inbox table."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_processed_event"
down_revision: str | None = "0001_baseline"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ProcessedEvent",
        sa.Column("consumerName", sa.String(length=255), nullable=False),
        sa.Column("eventId", sa.UUID(), nullable=False),
        sa.Column(
            "processedAt",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("consumerName", "eventId"),
    )


def downgrade() -> None:
    op.drop_table("ProcessedEvent")
