"""Store the current TF-IDF product snapshot in the AI database."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_product_vector"
down_revision: str | None = "0002_processed_event"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ProductVector",
        sa.Column("productId", sa.Uuid(), primary_key=True),
        sa.Column("modelVersion", sa.Uuid(), nullable=False),
        sa.Column("weights", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ProductVector")
