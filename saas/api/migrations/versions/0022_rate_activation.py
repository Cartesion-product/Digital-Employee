"""Use the original publication time for rates created before scheduling."""

import sqlalchemy as sa
from alembic import op

revision = "0022_rate_activation"
down_revision = "0021_operations_reconciliation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_rates", sa.Column("effective_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE model_rates SET effective_at = created_at")
    op.alter_column("model_rates", "effective_at", nullable=False, server_default=sa.func.now())
    op.create_index("ix_model_rate_effective", "model_rates", ["model_id", "effective_at", "revision"])


def downgrade() -> None:
    op.drop_index("ix_model_rate_effective", table_name="model_rates")
    op.drop_column("model_rates", "effective_at")
