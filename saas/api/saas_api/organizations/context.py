"""Account context and enterprise capability calculation shared by all clients."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.schemas import Account
from .models import Department, MemberDepartment, Membership, PlatformRole, Tenant

PLATFORM_PERMISSIONS = (
    "platform.audit.read",
    "platform.models.manage",
    "platform.tenants.manage",
    "platform.users.manage",
)
MEMBER_PERMISSIONS = ("catalog.read", "model.invoke")
ADMIN_PERMISSIONS = (
    "tenant.audit.read",
    "tenant.departments.manage",
    "tenant.invitations.manage",
    "tenant.members.manage",
    "tenant.models.manage",
    "tenant.resources.manage",
    "tenant.purchase",
)


class DepartmentView(BaseModel):
    id: UUID
    name: str


class MembershipView(BaseModel):
    membership_id: UUID
    tenant_id: UUID
    tenant_name: str
    status: Literal["active", "suspended"]
    role: Literal["admin", "employee"]
    departments: list[DepartmentView]
    permissions: tuple[str, ...]
    billing_department_id: UUID | None


class AccountContext(BaseModel):
    user_id: UUID
    personal_workspace_id: UUID
    platform_permissions: tuple[str, ...]
    memberships: list[MembershipView]


def tenant_permissions(role: str, tenant_status: str) -> tuple[str, ...]:
    if tenant_status != "active" or role not in {"admin", "employee"}:
        return ()
    return (
        MEMBER_PERMISSIONS + ADMIN_PERMISSIONS
        if role == "admin"
        else MEMBER_PERMISSIONS
    )


def read_context(db: Session, account: Account) -> AccountContext:
    operator = db.get(PlatformRole, (account.id, "operator"))
    rows = db.execute(
        select(Membership, Tenant, Department)
        .select_from(Membership)
        .join(Tenant, Tenant.id == Membership.tenant_id)
        .outerjoin(
            MemberDepartment,
            (MemberDepartment.tenant_id == Membership.tenant_id)
            & (MemberDepartment.membership_id == Membership.id),
        )
        .outerjoin(
            Department,
            (Department.tenant_id == Membership.tenant_id)
            & (Department.id == MemberDepartment.department_id)
            & Department.active,
        )
        .where(Membership.user_id == account.id, Membership.status == "active")
        .order_by(Tenant.id, Department.name, Department.id)
    ).all()
    memberships = []
    if rows:
        membership, tenant, _ = rows[0]
        departments = [
            DepartmentView(id=dept.id, name=dept.name)
            for _, _, dept in rows
            if dept is not None
        ]
        memberships.append(
            MembershipView(
                membership_id=membership.id,
                tenant_id=tenant.id,
                tenant_name=tenant.name,
                status=tenant.status,
                role=membership.role,
                departments=departments,
                permissions=tenant_permissions(membership.role, tenant.status),
                billing_department_id=departments[0].id
                if tenant.status == "active" and len(departments) == 1
                else None,
            )
        )
    return AccountContext(
        user_id=account.id,
        personal_workspace_id=account.personal_workspace_id,
        platform_permissions=PLATFORM_PERMISSIONS if operator else (),
        memberships=memberships,
    )
