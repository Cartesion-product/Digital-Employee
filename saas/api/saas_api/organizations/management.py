"""Organization changes and audit records shared by tenant routes."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import User
from .context import tenant_permissions
from .models import AuditEvent, Department, MemberDepartment, Membership, PlatformRole, Tenant
from .resource_models import ConnectorGrant


class MemberChange(BaseModel):
    role: Literal["admin", "employee"] | None = None
    department_ids: Annotated[set[UUID], Field(max_length=20)] | None = None
    status: Literal["removed"] | None = None

    @model_validator(mode="after")
    def validate_change(self):
        if self.status and (self.role is not None or self.department_ids is not None):
            raise ValueError("Removing a member cannot change their role or departments")
        if self.status is None and self.role is None and self.department_ids is None:
            raise ValueError("Provide a membership change")
        return self


class MemberView(BaseModel):
    id: UUID
    role: Literal["admin", "employee"]
    status: Literal["active", "left", "removed"]
    department_ids: list[UUID]


class TenantStatus(BaseModel):
    status: Literal["active", "suspended"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None


class AuditView(BaseModel):
    id: UUID
    tenant_id: UUID | None
    actor_id: UUID
    actor_role: str
    action: str
    object_id: UUID
    request_id: str
    reason: str | None
    occurred_at: datetime


def audit(
    db: Session,
    tenant_id: UUID | None,
    actor_id: UUID,
    role: str,
    action: str,
    target_id: UUID,
    request_id: str,
    *,
    reason: str | None = None,
):
    db.add(
        AuditEvent(
            id=uuid4(),
            tenant_id=tenant_id,
            actor_id=actor_id,
            actor_role=role,
            action=action,
            object_id=target_id,
            request_id=request_id,
            reason=reason,
        )
    )


def get_tenant(db: Session, tenant_id: UUID, *, lock: bool) -> Tenant:
    tenant = db.get(Tenant, tenant_id, with_for_update=lock)
    if tenant is None:
        raise ApiError(404, "tenant_not_found", "Enterprise not found")
    return tenant


def require_member(db: Session, tenant: Tenant, user_id: UUID, permission: str | None = None) -> Membership:
    member = db.scalar(
        select(Membership).where(
            Membership.tenant_id == tenant.id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    )
    if member is None:
        raise ApiError(404, "tenant_not_found", "Enterprise not found")
    if permission and permission not in tenant_permissions(member.role, tenant.status):
        raise ApiError(403, "tenant_permission_denied", "This enterprise role cannot perform this operation")
    return member


def checked_departments(db: Session, tenant_id: UUID, ids: set[UUID]) -> list[UUID]:
    departments = db.scalars(
        select(Department.id)
        .where(
            Department.tenant_id == tenant_id,
            Department.active,
            Department.id.in_(ids),
        )
        .order_by(Department.id)
    ).all()
    if set(departments) != ids:
        raise ApiError(422, "invalid_departments", "Select active departments from this enterprise")
    return list(departments)


def keep_an_admin(db: Session, membership: Membership) -> None:
    if (
        membership.role == "admin"
        and db.scalar(
            select(Membership.id)
            .join(User, User.id == Membership.user_id)
            .where(
                Membership.tenant_id == membership.tenant_id,
                Membership.id != membership.id,
                Membership.role == "admin",
                Membership.status == "active",
                User.disabled_at.is_(None),
            )
            .limit(1)
        )
        is None
    ):
        raise ApiError(409, "last_tenant_admin", "Assign a successor before removing the last administrator")


def member_view(db: Session, member: Membership) -> MemberView:
    departments = db.scalars(
        select(MemberDepartment.department_id)
        .where(
            MemberDepartment.tenant_id == member.tenant_id,
            MemberDepartment.membership_id == member.id,
        )
        .order_by(MemberDepartment.department_id)
    ).all()
    return MemberView(id=member.id, role=member.role, status=member.status, department_ids=list(departments))


def revoke_member_connectors(db: Session, member: Membership, actor_id: UUID, actor_role: str,
                             request_id: str, reason: str) -> None:
    grants = db.scalars(select(ConnectorGrant).where(
        ConnectorGrant.membership_id == member.id, ConnectorGrant.state != "revoked"
    ))
    for grant in grants:
        grant.state = "revoked"
        grant.revoked_at = datetime.now(UTC)
        grant.token_ciphertext = None
        grant.revoke_reason = reason
        audit(db, member.tenant_id, actor_id, actor_role, "connector.membership_revoked",
              grant.connector_id, request_id, reason=reason)


def change_member(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    member_id: UUID,
    body: MemberChange,
    request_id: str,
) -> MemberView:
    tenant = get_tenant(db, tenant_id, lock=True)
    actor_role = require_member(db, tenant, actor_id, "tenant.members.manage").role
    member = db.get(Membership, member_id)
    if member is None or member.tenant_id != tenant_id:
        raise ApiError(404, "membership_not_found", "Membership not found")
    if member.status != "active":
        if member.status == body.status:
            return member_view(db, member)
        raise ApiError(409, "membership_inactive", "Membership is inactive")
    if body.status == "removed":
        keep_an_admin(db, member)
        revoke_member_connectors(db, member, actor_id, actor_role, request_id, "membership_removed")
        member.status = "removed"
        member.ended_at = datetime.now(UTC)
        audit(db, tenant_id, actor_id, actor_role, "membership.removed", member.id, request_id)
        return member_view(db, member)
    if body.role is not None and member.role != body.role:
        if body.role == "admin" and db.get_one(User, member.user_id, with_for_update=True).disabled_at:
            raise ApiError(409, "invalid_admin_successor", "Choose another active enterprise member")
        keep_an_admin(db, member)
        revoke_member_connectors(db, member, actor_id, actor_role, request_id, "role_changed")
        member.role = body.role
        audit(db, tenant_id, actor_id, actor_role, "membership.role_changed", member.id, request_id)
    if body.department_ids is not None:
        previous_departments = member_view(db, member).department_ids
        departments = checked_departments(db, tenant_id, body.department_ids)
        if departments != previous_departments:
            revoke_member_connectors(db, member, actor_id, actor_role, request_id, "department_changed")
            db.execute(
                delete(MemberDepartment).where(
                    MemberDepartment.tenant_id == tenant_id,
                    MemberDepartment.membership_id == member.id,
                )
            )
            db.add_all(
                MemberDepartment(
                    tenant_id=tenant_id,
                    membership_id=member.id,
                    department_id=department_id,
                )
                for department_id in departments
            )
            audit(db, tenant_id, actor_id, actor_role, "membership.departments_changed", member.id, request_id)
    return member_view(db, member)


def leave(db: Session, tenant_id: UUID, actor_id: UUID, request_id: str) -> MemberView:
    tenant = get_tenant(db, tenant_id, lock=True)
    membership = require_member(db, tenant, actor_id)
    keep_an_admin(db, membership)
    revoke_member_connectors(db, membership, actor_id, membership.role, request_id, "membership_left")
    membership.status = "left"
    membership.ended_at = datetime.now(UTC)
    audit(db, tenant_id, actor_id, membership.role, "membership.left", membership.id, request_id)
    return member_view(db, membership)


def change_tenant_status(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    change: TenantStatus,
    request_id: str,
) -> TenantStatus:
    require_operator(db, actor_id)
    tenant = get_tenant(db, tenant_id, lock=True)
    if tenant.status != change.status:
        tenant.status = change.status
        tenant.suspension_reason = change.reason if change.status == "suspended" else None
        action = "tenant.suspended" if change.status == "suspended" else "tenant.resumed"
        audit(db, tenant_id, actor_id, "operator", action, tenant_id, request_id, reason=tenant.suspension_reason)
    return TenantStatus(status=tenant.status, reason=tenant.suspension_reason)


def require_operator(db: Session, user_id: UUID) -> None:
    if db.get(PlatformRole, (user_id, "operator")) is None:
        raise ApiError(403, "platform_permission_denied", "Platform operator permission is required")


def tenant_audit(db: Session, tenant_id: UUID, actor_id: UUID, limit: int) -> list[AuditView]:
    tenant = get_tenant(db, tenant_id, lock=False)
    require_member(db, tenant, actor_id, "tenant.audit.read")
    rows = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id)
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        .limit(limit)
    )
    return [AuditView.model_validate(row, from_attributes=True) for row in rows]
