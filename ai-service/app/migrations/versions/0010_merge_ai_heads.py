"""Merge the F18 fraud review and R16 recommendation log migration histories."""

from collections.abc import Sequence

revision: str = "0010_merge_ai_heads"
down_revision: tuple[str, str] = ("0009_fraud_case_review", "0009_recommendation_log")
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
