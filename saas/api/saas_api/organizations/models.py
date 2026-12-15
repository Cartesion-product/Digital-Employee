"""PostgreSQL constraints for enterprise organizations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..models import Base


class ModelPolicy:
    model_codes: Mapped[list[str] | None] = mapped_column(ARRAY(String(100)))
    model_revision: Mapped[int] = mapped_column(server_default="0")


class Tenant(ModelPolicy, Base):
    __tablename__ = "tenants"
    __table_args__ = (CheckConstraint("status IN ('active', 'suspended')", name="ck_tenants_status"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    suspension_reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlatformRole(Base):
    __tablename__ = "platform_roles"
    __table_args__ = (CheckConstraint("role = 'operator'", name="ck_platform_roles_role"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), primary_key=True)


class Membership(ModelPolicy, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_memberships_tenant_id"),
        CheckConstraint("role IN ('admin', 'employee')", name="ck_memberships_role"),
        CheckConstraint("status IN ('active', 'left', 'removed')", name="ck_memberships_status"),
        CheckConstraint(
            "(status = 'active') = (ended_at IS NULL)",
            name="ck_memberships_end",
        ),
        Index("uq_memberships_active_user", "user_id", unique=True, postgresql_where=text("status = 'active'")),
        Index("ix_memberships_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_departments_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "parent_id",
            "name",
            name="uq_departments_sibling_name",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ("tenant_id", "parent_id"),
            ("departments.tenant_id", "departments.id"),
            name="fk_departments_parent",
        ),
        CheckConstraint("parent_id <> id", name="ck_departments_parent"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    parent_id: Mapped[UUID | None] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(160))
    active: Mapped[bool] = mapped_column(server_default=text("true"))


class MemberDepartment(Base):
    __tablename__ = "member_departments"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "membership_id"),
            ("memberships.tenant_id", "memberships.id"),
            name="fk_member_departments_membership",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "department_id"),
            ("departments.tenant_id", "departments.id"),
            name="fk_member_departments_department",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    membership_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    department_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_invitation_tenant_id"),
        UniqueConstraint("tenant_id", "created_by", "request_key", name="uq_invitation_request"),
        ForeignKeyConstraint(
            ("tenant_id", "membership_id"),
            ("memberships.tenant_id", "memberships.id"),
            name="fk_invitation_membership",
        ),
        CheckConstraint("role IN ('admin', 'employee')", name="ck_invitation_role"),
        CheckConstraint("delivery IN ('pending', 'sent', 'failed')", name="ck_invitation_delivery"),
        CheckConstraint("revoked_at IS NULL OR membership_id IS NULL", name="ck_invitation_terminal"),
        Index("ix_invitations_recipient", "email", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(16))
    code_digest: Mapped[str] = mapped_column(String(64), unique=True)
    request_key: Mapped[str] = mapped_column(String(100))
    delivery: Mapped[str] = mapped_column(String(16), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    membership_id: Mapped[UUID | None] = mapped_column(Uuid)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvitationDepartment(Base):
    __tablename__ = "invitation_departments"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "invitation_id"),
            ("invitations.tenant_id", "invitations.id"),
            name="fk_invite_departments_invitation",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "department_id"),
            ("departments.tenant_id", "departments.id"),
            name="fk_invite_departments_department",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    invitation_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    department_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_tenant_time", "tenant_id", "occurred_at", "id"),
        Index("ix_audit_events_operator_time", "actor_role", "occurred_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[str] = mapped_column(String(24))
    action: Mapped[str] = mapped_column(String(48))
    object_id: Mapped[UUID] = mapped_column(Uuid)
    request_id: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(300))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TenantProvision(Base):
    __tablename__ = "tenant_provisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "invitation_id"),
            ("invitations.tenant_id", "invitations.id"),
            name="fk_tenant_provisions_invitation",
        ),
    )

    actor_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), unique=True)
    initial_name: Mapped[str] = mapped_column(String(160))
    invitation_id: Mapped[UUID] = mapped_column(Uuid)


class InvitationResend(Base):
    __tablename__ = "invitation_resends"
    __table_args__ = (Index("ix_invitation_resends_time", "invitation_id", "requested_at"),)

    invitation_id: Mapped[UUID] = mapped_column(ForeignKey("invitations.id"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
