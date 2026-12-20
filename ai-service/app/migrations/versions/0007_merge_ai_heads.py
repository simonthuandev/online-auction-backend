"""Merge the P05 outbox and R13/F15 migration histories."""

from collections.abc import Sequence

revision: str = "0007_merge_ai_heads"
down_revision: tuple[str, str] = ("0005_outbox_event", "0006_fraud_score")
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
