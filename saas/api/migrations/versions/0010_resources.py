"""Enterprise resources with append-only definitions and draft revisions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_resources"
down_revision = "0009_model_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "enterprise_resources",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("reachable", sa.Boolean()),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "id"),
        sa.UniqueConstraint("tenant_id", "kind", "name"),
        sa.CheckConstraint("kind IN ('skills','connectors','agents')", name="ck_resource_kind"),
    )
    op.create_table(
        "resource_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("version", sa.String(48), nullable=False),
        sa.Column("definition", JSONB(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "resource_id"], ["enterprise_resources.tenant_id", "enterprise_resources.id"]),
        sa.UniqueConstraint("resource_id", "revision"),
        sa.UniqueConstraint("resource_id", "version"),
    )


def downgrade():
    op.drop_table("resource_versions")
    op.drop_table("enterprise_resources")
