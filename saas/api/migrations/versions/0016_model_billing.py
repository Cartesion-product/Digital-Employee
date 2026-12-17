"""Attach model calls to versioned rates and credit reservations."""

import sqlalchemy as sa
from alembic import op


revision = "0016_model_billing"
down_revision = "0015_credit_reservations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("credit_reservations", sa.Column("personal_workspace_id", sa.Uuid()))
    op.alter_column("credit_reservations", "tenant_id", nullable=True)
    op.alter_column("credit_reservations", "membership_id", nullable=True)
    op.create_foreign_key(
        "fk_credit_reservation_personal_workspace",
        "credit_reservations",
        "personal_workspaces",
        ["personal_workspace_id"],
        ["id"],
    )
    op.create_check_constraint(
        "ck_credit_reservation_owner",
        "credit_reservations",
        "((tenant_id IS NOT NULL AND membership_id IS NOT NULL AND personal_workspace_id IS NULL) OR "
        "(tenant_id IS NULL AND membership_id IS NULL AND personal_workspace_id IS NOT NULL))",
    )

    for name, kind in (
        ("rate_id", sa.Uuid()),
        ("rate_revision", sa.Integer()),
        ("input_rate_units", sa.BigInteger()),
        ("output_rate_units", sa.BigInteger()),
        ("estimated_units", sa.BigInteger()),
        ("charged_units", sa.BigInteger()),
        ("reservation_id", sa.Uuid()),
        ("billing_state", sa.String(16)),
    ):
        op.add_column("model_calls", sa.Column(name, kind))
    op.create_foreign_key(
        "fk_model_call_rate", "model_calls", "model_rates", ["rate_id"], ["id"]
    )
    op.create_foreign_key(
        "fk_model_call_reservation",
        "model_calls",
        "credit_reservations",
        ["reservation_id"],
        ["id"],
    )
    op.execute(
        "UPDATE model_calls SET billing_state = 'unbilled' WHERE billing_state IS NULL"
    )
    op.alter_column(
        "model_calls", "billing_state", nullable=False, server_default="unbilled"
    )
    op.create_index("ix_model_calls_reservation", "model_calls", ["reservation_id"])


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        sa.text("SELECT count(*) FROM model_calls WHERE reservation_id IS NOT NULL")
    ):
        raise RuntimeError(
            "model billing history cannot be represented without reservations"
        )
    op.drop_index("ix_model_calls_reservation", table_name="model_calls")
    op.drop_constraint("fk_model_call_reservation", "model_calls", type_="foreignkey")
    op.drop_constraint("fk_model_call_rate", "model_calls", type_="foreignkey")
    for name in (
        "billing_state",
        "reservation_id",
        "charged_units",
        "estimated_units",
        "output_rate_units",
        "input_rate_units",
        "rate_revision",
        "rate_id",
    ):
        op.drop_column("model_calls", name)
    op.drop_constraint(
        "ck_credit_reservation_owner", "credit_reservations", type_="check"
    )
    op.drop_constraint(
        "fk_credit_reservation_personal_workspace",
        "credit_reservations",
        type_="foreignkey",
    )
    op.alter_column("credit_reservations", "membership_id", nullable=False)
    op.alter_column("credit_reservations", "tenant_id", nullable=False)
    op.drop_column("credit_reservations", "personal_workspace_id")
