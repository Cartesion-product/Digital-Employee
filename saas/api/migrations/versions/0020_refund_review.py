"""Track operator refund reviews and controlled credit reversals."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "0020_refund_review"
down_revision = "0019_membership_fulfillment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "purchase_refund_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "order_id",
            sa.Uuid(),
            sa.ForeignKey("purchase_orders.id"),
            nullable=False,
        ),
        sa.Column("channel", sa.String(length=48), nullable=False),
        sa.Column("external_refund_id", sa.String(length=160), nullable=False),
        sa.Column("refund_amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False),
        sa.Column(
            "status", sa.String(length=24), server_default="review", nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(length=64)),
        sa.Column("opened_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("resolved_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("request_id", sa.String(length=32), nullable=False),
        sa.Column("resolved_request_id", sa.String(length=32)),
        sa.Column("resolution_reason", sa.String(length=300)),
        sa.Column(
            "parsed_record",
            JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('review','credits_reversed','rejected')",
            name="ck_purchase_refund_review_status",
        ),
        sa.CheckConstraint(
            "refund_amount > 0 AND currency ~ '^[A-Z]{3}$'",
            name="ck_purchase_refund_review_amount",
        ),
        sa.CheckConstraint("attempts >= 0", name="ck_purchase_refund_review_attempts"),
        sa.UniqueConstraint(
            "channel", "external_refund_id", name="uq_purchase_refund_external_id"
        ),
    )
    op.create_index(
        "uq_purchase_refund_reversed_order",
        "purchase_refund_reviews",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'credits_reversed'"),
    )
    op.create_index(
        "ix_purchase_refund_review_queue",
        "purchase_refund_reviews",
        ["status", "created_at", "id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_purchase_refund_review_queue", table_name="purchase_refund_reviews"
    )
    op.drop_index(
        "uq_purchase_refund_reversed_order", table_name="purchase_refund_reviews"
    )
    op.drop_table("purchase_refund_reviews")
