"""Immutable desktop task ownership."""

from alembic import op
import sqlalchemy as sa

revision = "0008_task_owners"
down_revision = "0007_platform_ops"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "task_owners",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("personal_workspace_id", sa.Uuid(), sa.ForeignKey("personal_workspaces.id")),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("membership_id", sa.Uuid()),
        sa.Column("department_id", sa.Uuid()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "request_id", name="uq_task_owner_request"),
        sa.ForeignKeyConstraint(
            ("tenant_id", "membership_id"), ("memberships.tenant_id", "memberships.id"),
            name="fk_task_owner_membership",
        ),
        sa.ForeignKeyConstraint(
            ("tenant_id", "department_id"), ("departments.tenant_id", "departments.id"),
            name="fk_task_owner_department",
        ),
        sa.CheckConstraint(
            "(personal_workspace_id IS NOT NULL AND tenant_id IS NULL "
            "AND membership_id IS NULL AND department_id IS NULL) OR "
            "(personal_workspace_id IS NULL AND tenant_id IS NOT NULL "
            "AND membership_id IS NOT NULL AND department_id IS NOT NULL)",
            name="ck_task_owner_scope",
        ),
    )


def downgrade() -> None:
    op.drop_table("task_owners")
