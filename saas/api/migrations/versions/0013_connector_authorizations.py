"""Store employee grants and encrypted enterprise MCP proxy credentials."""

from alembic import op
import sqlalchemy as sa


revision = "0013_connector_authorizations"
down_revision = "0012_releases"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "connector_grants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), sa.ForeignKey("memberships.id"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("connector_id", sa.Uuid(), sa.ForeignKey("enterprise_resources.id"), nullable=False),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("resource_versions.id"), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("token_ciphertext", sa.LargeBinary()),
        sa.Column("revoke_reason", sa.String(64)),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("authorized_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "membership_id", "connector_id"),
        sa.CheckConstraint(
            "state IN ('pending','active','expired','revoked')", name="ck_connector_grant_state"
        ),
    )
    op.create_index("ix_connector_grants_member", "connector_grants", ["tenant_id", "membership_id", "state"])
    op.create_table(
        "connector_proxy_credentials",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("connector_id", sa.Uuid(), sa.ForeignKey("enterprise_resources.id"), nullable=False),
        sa.Column("version_id", sa.Uuid(), sa.ForeignKey("resource_versions.id"), nullable=False),
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "connector_id"),
    )


def downgrade():
    op.drop_table("connector_proxy_credentials")
    op.drop_index("ix_connector_grants_member", table_name="connector_grants")
    op.drop_table("connector_grants")
