"""Per-model provider settings and private inference audit records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011_model_calls"
down_revision = "0010_resources"
branch_labels = None
depends_on = None


def upgrade():
    for name, kind in (
        ("provider", sa.String(80)), ("upstream_model", sa.String(200)),
        ("base_url", sa.String(512)), ("key_ciphertext", sa.LargeBinary()),
        ("timeout", sa.Integer()), ("parameters", JSONB()),
    ):
        op.add_column("platform_models", sa.Column(name, kind))
    op.execute("""
        UPDATE platform_models SET provider = '阿里云百炼', upstream_model = code,
          timeout = 90, parameters = jsonb_build_object('enable_thinking', false)
    """)
    for name in ("provider", "upstream_model", "timeout", "parameters"):
        op.alter_column("platform_models", name, nullable=False)
    op.create_table(
        "model_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("task_owners.id"), nullable=False),
        sa.Column("model_id", sa.Uuid(), sa.ForeignKey("platform_models.id"), nullable=False),
        sa.Column("code", sa.String(100), nullable=False),
        sa.Column("provider", sa.String(80), nullable=False),
        sa.Column("upstream_model", sa.String(200), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("streaming", sa.Boolean(), nullable=False),
        sa.Column("is_test", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("http_status", sa.Integer()),
        sa.Column("duration_ms", sa.Integer()),
        sa.Column("first_byte_ms", sa.Integer()),
        sa.Column("response_bytes", sa.Integer()),
        sa.Column("provider_request_id", sa.String(256)),
        sa.Column("response_id", sa.String(256)),
        sa.Column("response_model", sa.String(256)),
        sa.Column("usage", JSONB()),
        sa.Column("finish_reason", sa.String(100)),
        sa.Column("error", sa.String(100)),
        sa.Column("request_body", sa.LargeBinary(), nullable=False),
        sa.Column("response_body", sa.LargeBinary()),
    )
    op.create_index("ix_calls_time", "model_calls", ["started_at", "id"])
    op.create_index("ix_calls_task", "model_calls", ["task_id", "started_at"])
    op.create_index("ix_calls_model", "model_calls", ["code", "started_at"])


def downgrade():
    op.drop_table("model_calls")
    for name in ("provider", "upstream_model", "base_url", "key_ciphertext", "timeout", "parameters"):
        op.drop_column("platform_models", name)
