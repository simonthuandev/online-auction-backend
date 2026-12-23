"""Add fraud case review consistency constraints and ordering indexes."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_fraud_case_review"
down_revision: str | None = "0008_fraud_case"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("FraudCase") as batch_op:
        batch_op.create_check_constraint(
            "FraudCase_review_consistency_check",
            "(status = 'PENDING' AND \"reviewedBy\" IS NULL "
            'AND "reviewedAt" IS NULL AND note IS NULL) OR '
            "(status IN ('CONFIRMED', 'DISMISSED') AND \"reviewedBy\" IS NOT NULL "
            'AND "reviewedAt" IS NOT NULL AND note IS NOT NULL)',
        )
        batch_op.create_check_constraint(
            "FraudCase_note_length_check",
            "note IS NULL OR (length(note) BETWEEN 1 AND 500)",
        )

    op.create_index(
        "FraudCase_created_id_idx",
        "FraudCase",
        [sa.text('"createdAt" DESC'), sa.text('"id" DESC')],
    )
    op.create_index(
        "FraudCase_status_created_id_idx",
        "FraudCase",
        ["status", sa.text('"createdAt" DESC'), sa.text('"id" DESC')],
    )


def downgrade() -> None:
    op.drop_index("FraudCase_status_created_id_idx", table_name="FraudCase")
    op.drop_index("FraudCase_created_id_idx", table_name="FraudCase")
    with op.batch_alter_table("FraudCase") as batch_op:
        batch_op.drop_constraint(
            "FraudCase_note_length_check",
            type_="check",
        )
        batch_op.drop_constraint(
            "FraudCase_review_consistency_check",
            type_="check",
        )
