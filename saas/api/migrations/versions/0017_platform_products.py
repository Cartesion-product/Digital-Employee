"""Create versioned platform products for membership and credit packages."""

from alembic import op
import sqlalchemy as sa


revision = "0017_platform_products"
down_revision = "0016_model_billing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "platform_products",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("sku", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("audience", sa.String(length=16), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default="draft", nullable=False
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("price_amount", sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column("credit_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("gift_units", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("duration_days", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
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
        sa.CheckConstraint(
            "kind IN ('monthly_membership', 'credit_pack')",
            name="ck_platform_products_kind",
        ),
        sa.CheckConstraint(
            "audience IN ('personal', 'enterprise', 'both')",
            name="ck_platform_products_audience",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'disabled', 'retired')",
            name="ck_platform_products_status",
        ),
        sa.CheckConstraint("price_amount > 0", name="ck_platform_products_price"),
        sa.CheckConstraint(
            "credit_units >= 0 AND gift_units >= 0", name="ck_platform_products_credits"
        ),
        sa.CheckConstraint(
            "(kind = 'monthly_membership' AND credit_units = 0 AND gift_units > 0) OR "
            "(kind = 'credit_pack' AND credit_units > 0)",
            name="ck_platform_products_benefits",
        ),
        sa.CheckConstraint(
            "duration_days BETWEEN 1 AND 3650", name="ck_platform_products_duration"
        ),
        sa.CheckConstraint(
            "version >= 1 AND revision >= 1", name="ck_platform_products_version"
        ),
        sa.CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name="ck_platform_products_currency"
        ),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sku", "version", name="uq_platform_products_sku_version"),
    )
    op.create_index(
        "uq_platform_products_active_version",
        "platform_products",
        ["sku", "status"],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'published')"),
    )
    op.create_index(
        "ix_platform_products_status_sku",
        "platform_products",
        ["status", "sku", "version"],
    )


def downgrade() -> None:
    op.drop_index("ix_platform_products_status_sku", table_name="platform_products")
    op.drop_table("platform_products")
