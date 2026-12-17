"""Add enterprise monthly quotas, request reservations and settlement allocations."""

from alembic import op
import sqlalchemy as sa


revision = "0015_credit_reservations"
down_revision = "0014_credit_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credit_quota_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope_type", sa.String(16), nullable=False),
        sa.Column("department_id", sa.Uuid()),
        sa.Column("membership_id", sa.Uuid()),
        sa.Column("monthly_limit_units", sa.BigInteger()),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(scope_type = 'enterprise' AND department_id IS NULL AND membership_id IS NULL) OR "
            "(scope_type = 'department' AND department_id IS NOT NULL AND membership_id IS NULL) OR "
            "(scope_type = 'employee' AND department_id IS NULL AND membership_id IS NOT NULL)",
            name="ck_credit_quota_policy_scope",
        ),
        sa.CheckConstraint("monthly_limit_units IS NULL OR monthly_limit_units >= 0", name="ck_credit_quota_limit"),
        sa.CheckConstraint("revision > 0", name="ck_credit_quota_revision"),
        sa.ForeignKeyConstraint(
            ("tenant_id", "department_id"), ("departments.tenant_id", "departments.id"),
            name="fk_credit_quota_department",
        ),
        sa.ForeignKeyConstraint(
            ("tenant_id", "membership_id"), ("memberships.tenant_id", "memberships.id"),
            name="fk_credit_quota_membership",
        ),
        sa.UniqueConstraint(
            "tenant_id", "scope_type", "department_id", "membership_id",
            name="uq_credit_quota_scope", postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_credit_quota_policies_tenant", "credit_quota_policies",
        ["tenant_id", "scope_type", "department_id", "membership_id"],
    )
    op.create_table(
        "credit_quota_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("policy_id", sa.Uuid(), sa.ForeignKey("credit_quota_policies.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cycle_start", sa.Date(), nullable=False),
        sa.Column("cycle_end", sa.Date(), nullable=False),
        sa.Column("used_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("reserved_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("policy_id", "cycle_start", name="uq_credit_quota_usage_cycle"),
        sa.CheckConstraint("cycle_end > cycle_start", name="ck_credit_quota_cycle"),
        sa.CheckConstraint("used_units >= 0 AND reserved_units >= 0", name="ck_credit_quota_usage_units"),
    )
    op.create_index("ix_credit_quota_usage_cycle", "credit_quota_usage", ["cycle_start", "cycle_end"])

    op.create_table(
        "credit_reservations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("credit_accounts.id"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("department_id", sa.Uuid()),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("cycle_start", sa.Date(), nullable=False),
        sa.Column("cycle_end", sa.Date(), nullable=False),
        sa.Column("reserved_units", sa.BigInteger(), nullable=False),
        sa.Column("settled_units", sa.BigInteger()),
        sa.Column("tenant_usage_id", sa.Uuid(), sa.ForeignKey("credit_quota_usage.id")),
        sa.Column("department_usage_id", sa.Uuid(), sa.ForeignKey("credit_quota_usage.id")),
        sa.Column("employee_usage_id", sa.Uuid(), sa.ForeignKey("credit_quota_usage.id")),
        sa.Column("status", sa.String(16), server_default="reserved", nullable=False),
        sa.Column("request_id", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ("tenant_id", "membership_id"), ("memberships.tenant_id", "memberships.id"),
            name="fk_credit_reservation_membership",
        ),
        sa.ForeignKeyConstraint(
            ("tenant_id", "department_id"), ("departments.tenant_id", "departments.id"),
            name="fk_credit_reservation_department",
        ),
        sa.CheckConstraint("reserved_units > 0", name="ck_credit_reservation_reserved"),
        sa.CheckConstraint("settled_units IS NULL OR settled_units >= 0", name="ck_credit_reservation_settled"),
        sa.CheckConstraint("cycle_end > cycle_start", name="ck_credit_reservation_cycle"),
        sa.CheckConstraint("status IN ('reserved', 'unknown', 'settled', 'released')", name="ck_credit_reservation_status"),
        sa.UniqueConstraint("account_id", "idempotency_key", name="uq_credit_reservation_request"),
        sa.UniqueConstraint("account_id", "id", name="uq_credit_reservation_account_id"),
    )
    op.create_index("ix_credit_reservations_tenant_status", "credit_reservations", ["tenant_id", "status", "cycle_start"])
    op.create_table(
        "credit_reservation_lots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("reservation_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=False),
        sa.Column("reserved_units", sa.BigInteger(), nullable=False),
        sa.Column("settled_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(
            ("account_id", "lot_id"), ("credit_lots.account_id", "credit_lots.id"),
            name="fk_reservation_lot_owner",
        ),
        sa.ForeignKeyConstraint(
            ("account_id", "reservation_id"), ("credit_reservations.account_id", "credit_reservations.id"),
            name="fk_reservation_lot_reservation_owner", ondelete="CASCADE",
        ),
        sa.UniqueConstraint("reservation_id", "lot_id", name="uq_credit_reservation_lot"),
        sa.CheckConstraint("reserved_units > 0", name="ck_credit_reservation_lot_reserved"),
        sa.CheckConstraint(
            "settled_units >= 0 AND settled_units <= reserved_units", name="ck_credit_reservation_lot_settled"
        ),
    )
    op.create_table(
        "credit_spend_allocations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=False),
        sa.Column("amount_units", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ("account_id", "entry_id"), ("credit_ledger_entries.account_id", "credit_ledger_entries.id"),
            name="fk_credit_spend_entry_owner",
        ),
        sa.ForeignKeyConstraint(
            ("account_id", "lot_id"), ("credit_lots.account_id", "credit_lots.id"),
            name="fk_credit_spend_lot_owner",
        ),
        sa.UniqueConstraint("entry_id", "lot_id", name="uq_credit_spend_allocation_lot"),
        sa.CheckConstraint("amount_units > 0", name="ck_credit_spend_allocation_amount"),
    )

    op.alter_column("credit_ledger_entries", "lot_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("credit_ledger_entries", sa.Column("reservation_id", sa.Uuid()))
    op.create_foreign_key(
        "fk_credit_entry_reservation", "credit_ledger_entries", "credit_reservations", ["account_id", "reservation_id"],
        ["account_id", "id"],
    )
    op.create_unique_constraint("uq_credit_entry_reservation", "credit_ledger_entries", ["reservation_id"])
    op.drop_constraint("ck_credit_entry_shape", "credit_ledger_entries", type_="check")
    op.create_check_constraint(
        "ck_credit_entry_shape",
        "credit_ledger_entries",
        "(entry_type = 'grant' AND amount_units > 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NULL "
        "AND reservation_id IS NULL) OR "
        "(entry_type = 'reversal' AND amount_units < 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NOT NULL "
        "AND reservation_id IS NULL) OR "
        "(entry_type = 'spend' AND amount_units < 0 AND lot_id IS NULL AND reverses_entry_id IS NULL "
        "AND reservation_id IS NOT NULL)",
    )
    op.execute("""
        CREATE FUNCTION reject_credit_spend_allocation_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'credit spend allocations are immutable';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER credit_spend_allocation_immutable
        BEFORE UPDATE OR DELETE ON credit_spend_allocations
        FOR EACH ROW EXECUTE FUNCTION reject_credit_spend_allocation_mutation()
    """)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT count(*) FROM credit_ledger_entries WHERE entry_type = 'spend'")):
        raise RuntimeError("credit spend history cannot be represented by the M14 ledger")
    op.execute("DROP TRIGGER credit_spend_allocation_immutable ON credit_spend_allocations")
    op.execute("DROP FUNCTION reject_credit_spend_allocation_mutation()")
    op.drop_table("credit_spend_allocations")
    op.drop_table("credit_reservation_lots")
    op.drop_constraint("ck_credit_entry_shape", "credit_ledger_entries", type_="check")
    op.drop_constraint("uq_credit_entry_reservation", "credit_ledger_entries", type_="unique")
    op.drop_constraint("fk_credit_entry_reservation", "credit_ledger_entries", type_="foreignkey")
    op.drop_column("credit_ledger_entries", "reservation_id")
    op.alter_column("credit_ledger_entries", "lot_id", existing_type=sa.Uuid(), nullable=False)
    op.create_check_constraint(
        "ck_credit_entry_shape",
        "credit_ledger_entries",
        "(entry_type = 'grant' AND amount_units > 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NULL) OR "
        "(entry_type = 'reversal' AND amount_units < 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NOT NULL)",
    )
    op.drop_index("ix_credit_reservations_tenant_status", table_name="credit_reservations")
    op.drop_table("credit_reservations")
    op.drop_index("ix_credit_quota_usage_cycle", table_name="credit_quota_usage")
    op.drop_table("credit_quota_usage")
    op.drop_index("ix_credit_quota_policies_tenant", table_name="credit_quota_policies")
    op.drop_table("credit_quota_policies")
