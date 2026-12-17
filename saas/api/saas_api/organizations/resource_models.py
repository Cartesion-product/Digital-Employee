"""Shared metadata for tenant skills, MCP services and template drafts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, LargeBinary,
    String, UniqueConstraint, Uuid, func,
)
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


class Release(Base):
    __tablename__ = "releases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("template_id", "version"),
        ForeignKeyConstraint(["tenant_id", "template_id"], ["enterprise_resources.tenant_id", "enterprise_resources.id"]),
        ForeignKeyConstraint(["template_id", "revision"], ["resource_versions.resource_id", "resource_versions.revision"]),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID]
    template_id: Mapped[UUID]
    revision: Mapped[int]
    version: Mapped[int]
    manifest: Mapped[dict] = mapped_column(JSONB)
    archive: Mapped[bytes] = mapped_column(deferred=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    request_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReleaseDepartment(Base):
    __tablename__ = "release_departments"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id", "release_id"], ["releases.tenant_id", "releases.id"]),
        ForeignKeyConstraint(["tenant_id", "department_id"], ["departments.tenant_id", "departments.id"]),
        Index("ix_release_scope", "tenant_id", "department_id"),
    )
    tenant_id: Mapped[UUID]
    release_id: Mapped[UUID] = mapped_column(primary_key=True)
    department_id: Mapped[UUID] = mapped_column(primary_key=True)


class ConnectorGrant(Base):
    __tablename__ = "connector_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "membership_id", "connector_id"),
        Index("ix_connector_grants_member", "tenant_id", "membership_id", "state"),
        CheckConstraint(
            "state IN ('pending','active','expired','revoked')", name="ck_connector_grant_state"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    membership_id: Mapped[UUID] = mapped_column(ForeignKey("memberships.id"), nullable=False)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    connector_id: Mapped[UUID] = mapped_column(ForeignKey("enterprise_resources.id"), nullable=False)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("resource_versions.id"), nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    token_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    revoke_reason: Mapped[str | None] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ConnectorProxyCredential(Base):
    __tablename__ = "connector_proxy_credentials"
    __table_args__ = (
        UniqueConstraint("tenant_id", "connector_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid, nullable=False)
    connector_id: Mapped[UUID] = mapped_column(ForeignKey("enterprise_resources.id"), nullable=False)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("resource_versions.id"), nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    active: Mapped[bool] = mapped_column(default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
