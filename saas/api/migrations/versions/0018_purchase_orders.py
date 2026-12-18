"""Persist immutable order terms, signed test payment receipts and pending fulfillment."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018_purchase_orders"
down_revision = "0017_platform_products"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "purchase_orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_key", sa.Uuid(), nullable=False),
        sa.Column("buyer_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column(
            "account_id", sa.Uuid(), sa.ForeignKey("credit_accounts.id"), nullable=False
        ),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("beneficiary", sa.String(320), nullable=False),
        sa.Column(
            "product_id",
            sa.Uuid(),
            sa.ForeignKey("platform_products.id"),
            nullable=False,
        ),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("amount", sa.Numeric(18, 4), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column(
            "payment_status", sa.String(16), server_default="pending", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("paid_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("buyer_id", "request_key", name="uq_order_buyer_request"),
        sa.UniqueConstraint("payment_id", name="uq_order_payment"),
        sa.CheckConstraint(
            "amount > 0 AND currency ~ '^[A-Z]{3}$'", name="ck_order_price"
        ),
        sa.CheckConstraint(
            "payment_status IN ('pending','paid','cancelled')", name="ck_order_payment"
        ),
    )
    op.create_index(
        "ix_order_history", "purchase_orders", ["account_id", "buyer_id", "created_at"]
    )
    op.execute("""
        CREATE FUNCTION protect_purchase_terms() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (to_jsonb(NEW) - 'payment_status' - 'paid_at')
               IS DISTINCT FROM (to_jsonb(OLD) - 'payment_status' - 'paid_at') THEN
                RAISE EXCEPTION 'Order terms are immutable';
            END IF;
            IF OLD.payment_status = 'paid' THEN
                RAISE EXCEPTION 'Settled orders are immutable';
            END IF;
            IF NEW.payment_status = OLD.payment_status THEN
                IF NEW.paid_at IS DISTINCT FROM OLD.paid_at THEN
                    RAISE EXCEPTION 'Payment settlement time is immutable';
                END IF;
            ELSIF NEW.payment_status = 'paid' AND OLD.payment_status IN ('pending','cancelled') THEN
                IF NEW.paid_at IS NULL THEN
                    RAISE EXCEPTION 'Paid orders require a settlement time';
                END IF;
            ELSIF NEW.payment_status = 'cancelled' AND OLD.payment_status = 'pending' THEN
                IF NEW.paid_at IS NOT NULL THEN
                    RAISE EXCEPTION 'Cancelled orders have no settlement time';
                END IF;
            ELSE
                RAISE EXCEPTION 'Invalid payment state transition';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION prevent_order_delete() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Order records are immutable';
            RETURN OLD;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER purchase_terms BEFORE UPDATE ON purchase_orders
        FOR EACH ROW EXECUTE FUNCTION protect_purchase_terms()
    """)
    op.execute("""
        CREATE TRIGGER purchase_no_delete BEFORE DELETE ON purchase_orders
        FOR EACH ROW EXECUTE FUNCTION prevent_order_delete()
    """)
    op.create_table(
        "payment_receipts",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "order_id", sa.Uuid(), sa.ForeignKey("purchase_orders.id"), nullable=False
        ),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("result IN ('paid','cancelled')", name="ck_payment_result"),
    )
    op.create_index("ix_payment_receipts_order", "payment_receipts", ["order_id"])
    op.execute("""
        CREATE FUNCTION prevent_receipt_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Payment receipts are immutable';
            RETURN OLD;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER payment_receipt_immutable BEFORE UPDATE OR DELETE ON payment_receipts
        FOR EACH ROW EXECUTE FUNCTION prevent_receipt_mutation()
    """)
    op.create_table(
        "fulfillment_events",
        sa.Column(
            "order_id", sa.Uuid(), sa.ForeignKey("purchase_orders.id"), primary_key=True
        ),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending','issued','review')", name="ck_fulfillment_status"
        ),
    )
    op.create_index(
        "ix_fulfillment_queue", "fulfillment_events", ["status", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("fulfillment_events")
    op.drop_table("payment_receipts")
    op.drop_table("purchase_orders")
    op.execute("DROP FUNCTION prevent_receipt_mutation()")
    op.execute("DROP FUNCTION prevent_order_delete()")
    op.execute("DROP FUNCTION protect_purchase_terms()")
