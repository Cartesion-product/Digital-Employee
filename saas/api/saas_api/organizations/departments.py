"""Department hierarchy and dependency checks shared by Web and REST."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import BaseModel, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..errors import ApiError
from .management import audit, get_tenant, require_member
from .models import Department, Invitation, InvitationDepartment, MemberDepartment, Membership
from .resource_models import Release, ReleaseDepartment


def release_counts(db: Session, tenant_id: UUID) -> dict[UUID, int]:
    pairs = db.execute(
        select(ReleaseDepartment.department_id, func.count(Release.template_id.distinct()))
        .join(Release, Release.id == ReleaseDepartment.release_id)
        .where(ReleaseDepartment.tenant_id == tenant_id, Release.withdrawn_at.is_(None))
        .group_by(ReleaseDepartment.department_id)
    )
    return dict(pairs.all())


DEPARTMENTS_PERMISSION = "tenant.departments.manage"
DepartmentName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class NewDepartment(BaseModel):
    name: DepartmentName
    parent_id: UUID | None = None


class DepartmentChange(BaseModel):
    name: DepartmentName | None = None
    parent_id: UUID | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def require_change(self):
        if self.name is None and self.active is None and "parent_id" not in self.model_fields_set:
            raise ValueError("Provide a department change")
        return self


class DepartmentRow(BaseModel):
    id: UUID
    name: str
    parent_id: UUID | None
    active: bool
    member_count: int
    pending_invitation_count: int
    published_agent_count: int


class DepartmentDirectory(BaseModel):
    tenant_id: UUID
    tenant_name: str
    departments: list[DepartmentRow]


def member_counts(db: Session, tenant_id: UUID) -> dict[UUID, int]:
    pairs = db.execute(
        select(MemberDepartment.department_id, func.count())
        .join(
            Membership,
            (Membership.tenant_id == MemberDepartment.tenant_id) & (Membership.id == MemberDepartment.membership_id),
        )
        .where(MemberDepartment.tenant_id == tenant_id, Membership.status == "active")
        .group_by(MemberDepartment.department_id)
    )
    return dict(pairs.all())


def pending_invitation_counts(db: Session, tenant_id: UUID) -> dict[UUID, int]:
    pairs = db.execute(
        select(InvitationDepartment.department_id, func.count())
        .join(
            Invitation,
            (Invitation.tenant_id == InvitationDepartment.tenant_id)
            & (Invitation.id == InvitationDepartment.invitation_id),
        )
        .where(
            InvitationDepartment.tenant_id == tenant_id,
            Invitation.membership_id.is_(None),
            Invitation.revoked_at.is_(None),
            Invitation.expires_at > datetime.now(UTC),
        )
        .group_by(InvitationDepartment.department_id)
    )
    return dict(pairs.all())


def department_row(dept: Department, members: int = 0, pending: int = 0, published: int = 0) -> DepartmentRow:
    return DepartmentRow(
        id=dept.id,
        name=dept.name,
        parent_id=dept.parent_id,
        active=dept.active,
        member_count=members,
        pending_invitation_count=pending,
        published_agent_count=published,
    )


def department_directory(db: Session, tenant_id: UUID, actor_id: UUID) -> DepartmentDirectory:
    tenant = get_tenant(db, tenant_id, lock=False)
    require_member(db, tenant, actor_id, DEPARTMENTS_PERMISSION)
    members = member_counts(db, tenant_id)
    pending = pending_invitation_counts(db, tenant_id)
    published = release_counts(db, tenant_id)
    rows = db.scalars(
        select(Department).where(Department.tenant_id == tenant_id).order_by(Department.name, Department.id)
    )
    return DepartmentDirectory(
        tenant_id=tenant_id,
        tenant_name=tenant.name,
        departments=[department_row(dept, members.get(dept.id, 0), pending.get(dept.id, 0), published.get(dept.id, 0))
                     for dept in rows],
    )


def check_parent(db: Session, tenant_id: UUID, parent_id: UUID | None, department_id: UUID) -> None:
    visited = {department_id}
    while parent_id is not None:
        if parent_id in visited:
            raise ApiError(422, "department_cycle", "A department cannot contain itself or its ancestors")
        visited.add(parent_id)
        parent = db.get(Department, parent_id)
        if parent is None or parent.tenant_id != tenant_id or not parent.active:
            raise ApiError(422, "invalid_parent_department", "Choose an active parent from this enterprise")
        parent_id = parent.parent_id


def check_name(db: Session, tenant_id: UUID, parent_id: UUID | None, name: str, department_id: UUID) -> None:
    existing = db.scalar(
        select(Department.id).where(
            Department.tenant_id == tenant_id,
            Department.parent_id == parent_id,
            Department.name == name,
            Department.id != department_id,
        )
    )
    if existing is not None:
        raise ApiError(409, "department_name_exists", "A sibling department already uses this name")


def create_department(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    body: NewDepartment,
    request_id: str,
) -> DepartmentRow:
    tenant = get_tenant(db, tenant_id, lock=True)
    actor = require_member(db, tenant, actor_id, DEPARTMENTS_PERMISSION)
    department_id = uuid4()
    check_parent(db, tenant_id, body.parent_id, department_id)
    check_name(db, tenant_id, body.parent_id, body.name, department_id)
    dept = Department(id=department_id, tenant_id=tenant_id, name=body.name, parent_id=body.parent_id, active=True)
    db.add(dept)
    audit(db, tenant.id, actor_id, actor.role, "department.created", dept.id, request_id)
    return department_row(dept)


def change_department(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    department_id: UUID,
    body: DepartmentChange,
    request_id: str,
) -> DepartmentRow:
    tenant = get_tenant(db, tenant_id, lock=True)
    actor = require_member(db, tenant, actor_id, DEPARTMENTS_PERMISSION)
    dept = db.get(Department, department_id)
    if dept is None or dept.tenant_id != tenant_id:
        raise ApiError(404, "department_not_found", "Department not found")
    name = body.name if body.name is not None else dept.name
    parent_id = body.parent_id if "parent_id" in body.model_fields_set else dept.parent_id
    active = body.active if body.active is not None else dept.active
    members = member_counts(db, tenant_id).get(dept.id, 0)
    pending = pending_invitation_counts(db, tenant_id).get(dept.id, 0)
    published = release_counts(db, tenant_id).get(dept.id, 0)

    if parent_id != dept.parent_id or (active and not dept.active):
        check_parent(db, tenant_id, parent_id, dept.id)
    if (name, parent_id) != (dept.name, dept.parent_id):
        check_name(db, tenant_id, parent_id, name, dept.id)
    if dept.active and not active:
        if published:
            raise ApiError(409, "department_has_releases", "请先撤回该部门的所有发布版本。")
        child = db.scalar(
            select(Department.id)
            .where(
                Department.tenant_id == tenant_id,
                Department.parent_id == dept.id,
                Department.active,
            )
            .limit(1)
        )
        if members or pending or child is not None:
            raise ApiError(
                409,
                "department_in_use",
                "Reassign its active members and child departments, and withdraw pending invitations before disabling",
            )
    if (name, parent_id, active) != (dept.name, dept.parent_id, dept.active):
        dept.name, dept.parent_id, dept.active = name, parent_id, active
        audit(db, tenant.id, actor_id, actor.role, "department.changed", dept.id, request_id)
    return department_row(dept, members, pending, published)
