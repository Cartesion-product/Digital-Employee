"""Count verified replays separately from immutable payment receipts."""

import sqlalchemy as sa
from alembic import op

revision = "0023_payment_replays"
down_revision = "0022_rate_activation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Older immutable receipts did not record the originating request.
    op.add_column("payment_receipts", sa.Column("request_id", sa.String(32)))
    op.create_table(
        "payment_receipt_replays",
        sa.Column("event_id", sa.Uuid(), sa.ForeignKey("payment_receipts.event_id"), primary_key=True),
        sa.Column("repeats", sa.BigInteger(), nullable=False),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("last_received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("repeats > 0", name="ck_payment_replays_positive"),
    )


def downgrade() -> None:
    op.drop_table("payment_receipt_replays")
    op.drop_column("payment_receipts", "request_id")
