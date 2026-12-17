"""Create personal and enterprise credit accounts with append-only ledger entries."""

from alembic import op
import sqlalchemy as sa


revision = "0014_credit_ledger"
down_revision = "0013_connector_authorizations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "credit_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("personal_workspace_id", sa.Uuid(), sa.ForeignKey("personal_workspaces.id")),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("balance_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(personal_workspace_id IS NOT NULL AND tenant_id IS NULL) OR "
            "(personal_workspace_id IS NULL AND tenant_id IS NOT NULL)",
            name="ck_credit_accounts_owner",
        ),
        sa.CheckConstraint("balance_units >= 0", name="ck_credit_accounts_balance"),
        sa.UniqueConstraint("personal_workspace_id", name="uq_credit_accounts_personal"),
        sa.UniqueConstraint("tenant_id", name="uq_credit_accounts_tenant"),
    )
    op.create_table(
        "credit_lots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("credit_accounts.id"), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("source_key", sa.String(120), nullable=False),
        sa.Column("original_units", sa.BigInteger(), nullable=False),
        sa.Column("remaining_units", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("account_id", "source_type", "source_key", name="uq_credit_lot_source"),
        sa.UniqueConstraint("account_id", "id", name="uq_credit_lot_account_id"),
        sa.CheckConstraint("original_units > 0", name="ck_credit_lots_original"),
        sa.CheckConstraint("remaining_units >= 0 AND remaining_units <= original_units", name="ck_credit_lots_remaining"),
    )
    op.create_index("ix_credit_lots_expiry", "credit_lots", ["account_id", "expires_at"])
    op.create_table(
        "credit_ledger_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("credit_accounts.id"), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=False),
        sa.Column("entry_type", sa.String(16), nullable=False),
        sa.Column("amount_units", sa.BigInteger(), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("source_key", sa.String(120), nullable=False),
        sa.Column("idempotency_key", sa.String(120), nullable=False),
        sa.Column("reverses_entry_id", sa.Uuid(), sa.ForeignKey("credit_ledger_entries.id")),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("request_id", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ("account_id", "lot_id"), ("credit_lots.account_id", "credit_lots.id"),
            name="fk_credit_entry_lot",
        ),
        sa.UniqueConstraint("account_id", "idempotency_key", name="uq_credit_entry_idempotency"),
        sa.UniqueConstraint("account_id", "source_type", "source_key", name="uq_credit_entry_source"),
        sa.UniqueConstraint("account_id", "id", name="uq_credit_entry_account_id"),
        sa.UniqueConstraint("reverses_entry_id", name="uq_credit_entry_reversal"),
        sa.ForeignKeyConstraint(
            ("account_id", "reverses_entry_id"), ("credit_ledger_entries.account_id", "credit_ledger_entries.id"),
            name="fk_credit_entry_reversal_account",
        ),
        sa.CheckConstraint(
            "(entry_type = 'grant' AND amount_units > 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NULL) OR "
            "(entry_type = 'reversal' AND amount_units < 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NOT NULL)",
            name="ck_credit_entry_shape",
        ),
        sa.CheckConstraint("amount_units <> 0", name="ck_credit_entry_amount"),
    )
    op.create_index("ix_credit_entries_account_created", "credit_ledger_entries", ["account_id", "created_at", "id"])

    op.execute(sa.text(
        "INSERT INTO credit_accounts (id, personal_workspace_id) "
        "SELECT id, id FROM personal_workspaces ON CONFLICT DO NOTHING"
    ))
    op.execute(sa.text(
        "INSERT INTO credit_accounts (id, tenant_id) SELECT id, id FROM tenants ON CONFLICT DO NOTHING"
    ))

    op.execute("""
        CREATE FUNCTION create_personal_credit_account() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO credit_accounts (id, personal_workspace_id) VALUES (NEW.id, NEW.id);
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE FUNCTION create_enterprise_credit_account() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO credit_accounts (id, tenant_id) VALUES (NEW.id, NEW.id);
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER personal_workspace_credit_account
        AFTER INSERT ON personal_workspaces FOR EACH ROW EXECUTE FUNCTION create_personal_credit_account()
    """)
    op.execute("""
        CREATE TRIGGER tenant_credit_account
        AFTER INSERT ON tenants FOR EACH ROW EXECUTE FUNCTION create_enterprise_credit_account()
    """)
    op.execute("""
        CREATE FUNCTION reject_credit_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'credit ledger entries are immutable';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER credit_ledger_immutable
        BEFORE UPDATE OR DELETE ON credit_ledger_entries FOR EACH ROW EXECUTE FUNCTION reject_credit_ledger_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER credit_ledger_immutable ON credit_ledger_entries")
    op.execute("DROP TRIGGER tenant_credit_account ON tenants")
    op.execute("DROP TRIGGER personal_workspace_credit_account ON personal_workspaces")
    op.execute("DROP FUNCTION reject_credit_ledger_mutation()")
    op.execute("DROP FUNCTION create_enterprise_credit_account()")
    op.execute("DROP FUNCTION create_personal_credit_account()")
    op.drop_index("ix_credit_entries_account_created", table_name="credit_ledger_entries")
    op.drop_table("credit_ledger_entries")
    op.drop_index("ix_credit_lots_expiry", table_name="credit_lots")
    op.drop_table("credit_lots")
    op.drop_table("credit_accounts")
