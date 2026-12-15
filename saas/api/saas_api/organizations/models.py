"""PostgreSQL constraints for enterprise organizations."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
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


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (CheckConstraint("status IN ('active', 'suspended')", name="ck_tenants_status"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PlatformRole(Base):
    __tablename__ = "platform_roles"
    __table_args__ = (CheckConstraint("role = 'operator'", name="ck_platform_roles_role"),)

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), primary_key=True)


class Membership(Base):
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
