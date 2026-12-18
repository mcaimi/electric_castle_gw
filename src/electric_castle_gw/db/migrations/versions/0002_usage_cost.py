"""usage cost

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usage_records", sa.Column("cost", sa.Float(), nullable=True))
    # Existing records are priced at the models' current prices: no earlier price is known.
    op.execute(
        """
        UPDATE usage_records SET cost = (
            SELECT (
                usage_records.input_tokens * COALESCE(m.input_price_per_mtok, 0)
                + usage_records.output_tokens * COALESCE(m.output_price_per_mtok, 0)
            ) / 1000000.0
            FROM models m WHERE m.id = usage_records.model_id
        )
        WHERE model_id IN (
            SELECT id FROM models
            WHERE input_price_per_mtok IS NOT NULL OR output_price_per_mtok IS NOT NULL
        )
        """
    )


def downgrade() -> None:
    with op.batch_alter_table("usage_records") as batch:
        batch.drop_column("cost")
