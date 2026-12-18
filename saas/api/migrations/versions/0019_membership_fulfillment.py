"""Fulfill paid orders into credit batches and membership cycles."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "0019_membership_fulfillment"
down_revision = "0018_purchase_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fulfillment_events",
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "fulfillment_events", sa.Column("last_error", sa.String(length=64))
    )
    op.add_column(
        "fulfillment_events",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_table(
        "membership_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "account_id", sa.Uuid(), sa.ForeignKey("credit_accounts.id"), nullable=False
        ),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("buyer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("product_sku", sa.String(length=64), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("current_period", sa.Integer(), server_default="0", nullable=False),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('active','cancelled','expired')",
            name="ck_membership_subscription_status",
        ),
        sa.CheckConstraint(
            "current_period >= 0 AND current_period_end > current_period_start",
            name="ck_membership_subscription_period",
        ),
    )
    op.create_index(
        "uq_membership_subscription_current_account",
        "membership_subscriptions",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('active','cancelled')"),
    )
    op.create_index(
        "ix_membership_subscription_expiry",
        "membership_subscriptions",
        ["status", "current_period_end"],
    )
    op.create_table(
        "membership_credit_cycles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "subscription_id",
            sa.Uuid(),
            sa.ForeignKey("membership_subscriptions.id"),
            nullable=False,
        ),
        sa.Column("period", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Uuid(), sa.ForeignKey("purchase_orders.id"), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gift_units", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="scheduled", nullable=False),
        sa.Column("credit_entry_id", sa.Uuid(), sa.ForeignKey("credit_ledger_entries.id")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("issued_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "subscription_id", "period", name="uq_membership_cycle_period"
        ),
        sa.UniqueConstraint("order_id", name="uq_membership_cycle_order"),
        sa.UniqueConstraint("credit_entry_id", name="uq_membership_cycle_credit_entry"),
        sa.CheckConstraint(
            "status IN ('scheduled','issued')", name="ck_membership_cycle_status"
        ),
        sa.CheckConstraint(
            "period >= 1 AND gift_units > 0 AND period_end > period_start",
            name="ck_membership_cycle_terms",
        ),
    )
    op.create_index(
        "ix_membership_cycles_due",
        "membership_credit_cycles",
        ["status", "period_start"],
    )


def downgrade() -> None:
    op.drop_table("membership_credit_cycles")
    op.drop_index(
        "ix_membership_subscription_expiry", table_name="membership_subscriptions"
    )
    op.drop_index(
        "uq_membership_subscription_current_account",
        table_name="membership_subscriptions",
    )
    op.drop_table("membership_subscriptions")
    op.drop_column("fulfillment_events", "updated_at")
    op.drop_column("fulfillment_events", "last_error")
    op.drop_column("fulfillment_events", "attempts")
