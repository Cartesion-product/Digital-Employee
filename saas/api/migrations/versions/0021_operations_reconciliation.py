"""Persist signed payment callback mismatches for operations reconciliation."""

import sqlalchemy as sa
from alembic import op


revision = "0021_operations_reconciliation"
down_revision = "0020_refund_review"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payment_callback_failures",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("outcome_code", sa.String(length=48), nullable=False),
        sa.Column("request_id", sa.String(length=32), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "result IN ('paid','cancelled')",
            name="ck_payment_callback_failure_result",
        ),
        sa.CheckConstraint(
            "amount > 0 AND currency ~ '^[A-Z]{3}$'",
            name="ck_payment_callback_failure_amount",
        ),
        sa.CheckConstraint(
            "outcome_code IN ('payment_not_found','payment_mismatch','event_conflict')",
            name="ck_payment_callback_failure_outcome",
        ),
    )
    op.create_index(
        "ix_payment_callback_failures_time",
        "payment_callback_failures",
        ["received_at", "id"],
    )
    op.create_index(
        "ix_payment_callback_failures_order",
        "payment_callback_failures",
        ["order_id", "received_at"],
    )
    op.create_index(
        "ix_payment_callback_failures_event",
        "payment_callback_failures",
        ["event_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_payment_callback_failures_event", table_name="payment_callback_failures"
    )
    op.drop_index(
        "ix_payment_callback_failures_order", table_name="payment_callback_failures"
    )
    op.drop_index(
        "ix_payment_callback_failures_time", table_name="payment_callback_failures"
    )
    op.drop_table("payment_callback_failures")
