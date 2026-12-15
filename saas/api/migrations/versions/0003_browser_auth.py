"""Add client-bound sessions, desktop authorization and password recovery."""

import sqlalchemy as sa
from alembic import op

revision = "0003_browser_auth"
down_revision = "0002_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_sessions", sa.Column("client", sa.String(16), nullable=False, server_default="api"))
    op.create_table(
        "desktop_authorizations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("redirect_uri", sa.String(128), nullable=False),
        sa.Column("state", sa.String(128), nullable=False),
        sa.Column("challenge", sa.String(43), nullable=False),
        sa.Column("browser_digest", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("code_digest", sa.String(64), unique=True),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_desktop_authorizations_expires_at", "desktop_authorizations", ["expires_at"])
    op.create_table(
        "password_resets",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("token_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("password_resets")
    op.drop_table("desktop_authorizations")
    op.drop_column("auth_sessions", "client")
