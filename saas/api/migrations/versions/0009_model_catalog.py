"""Move the Alibaba Cloud model selection into the platform catalog."""

from alembic import op
import sqlalchemy as sa

revision = "0009_model_catalog"
down_revision = "0008_task_owners"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("tenants", "memberships"):
        op.add_column(table, sa.Column("model_codes", sa.ARRAY(sa.String(100))))
        op.add_column(table, sa.Column("model_revision", sa.Integer(), nullable=False, server_default="0"))
    op.create_table(
        "platform_models",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(100), nullable=False, unique=True),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("NOT is_default OR active", name="ck_default_active"),
    )
    op.create_index("uq_platform_default", "platform_models", ["is_default"],
                    unique=True, postgresql_where=sa.text("is_default"))
    op.execute("""
        INSERT INTO platform_models (id, code, label, active, is_default, revision) VALUES
        (gen_random_uuid(), 'deepseek-v4.1-flash', 'DeepSeek V4.1 Flash', true, true, 1),
        (gen_random_uuid(), 'qwen-plus', 'Qwen Plus', true, false, 1),
        (gen_random_uuid(), 'qwen-flash', 'Qwen Flash', true, false, 1)
    """)
    op.create_table(
        "model_rates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("model_id", sa.Uuid(), sa.ForeignKey("platform_models.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("input_points", sa.Numeric(14, 4), nullable=False),
        sa.Column("output_points", sa.Numeric(14, 4), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("model_id", "revision"),
        sa.CheckConstraint("input_points >= 0 AND output_points >= 0", name="ck_model_rate_positive"),
    )


def downgrade() -> None:
    for table in ("tenants", "memberships"):
        op.drop_column(table, "model_revision")
        op.drop_column(table, "model_codes")
    op.drop_table("model_rates")
    op.drop_table("platform_models")
