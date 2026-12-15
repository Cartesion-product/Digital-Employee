"""Shared metadata for tenant skills, MCP services and template drafts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..models import Base


class Resource(Base):
    __tablename__ = "enterprise_resources"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "kind", "name"),
        CheckConstraint("kind IN ('skills','connectors','agents')", name="ck_resource_kind"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int]
    active: Mapped[bool] = mapped_column(default=True)
    reachable: Mapped[bool | None]
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Version(Base):
    __tablename__ = "resource_versions"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "resource_id"], ["enterprise_resources.tenant_id", "enterprise_resources.id"]),
        UniqueConstraint("resource_id", "revision"),
        UniqueConstraint("resource_id", "version"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    resource_id: Mapped[UUID]
    revision: Mapped[int]
    version: Mapped[str] = mapped_column(String(48))
    definition: Mapped[dict] = mapped_column(JSONB)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    request_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
