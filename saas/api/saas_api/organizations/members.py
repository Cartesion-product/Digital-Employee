"""Enterprise member lists and explicit administrator handoff."""

from collections import defaultdict
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..models import PasswordIdentity, User
from .management import MemberView, audit, get_tenant, member_view, require_member
from .models import MemberDepartment, Membership

MANAGE_MEMBERS = "tenant.members.manage"


class DirectoryMember(MemberView):
    email: str
    account_disabled: bool


class MemberDirectory(BaseModel):
    tenant_name: str
    viewer_membership_id: UUID
    items: list[DirectoryMember]
    next_cursor: UUID | None


def list_members(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    query: str,
    cursor: UUID | None,
    limit: int,
    department_id: UUID | None = None,
) -> MemberDirectory:
    tenant = get_tenant(db, tenant_id, lock=False)
    actor = require_member(db, tenant, actor_id, MANAGE_MEMBERS)
    statement = (
        select(Membership, PasswordIdentity.email, User.disabled_at)
        .join(PasswordIdentity, PasswordIdentity.user_id == Membership.user_id)
        .join(User, User.id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id)
        .order_by(Membership.id)
        .limit(limit + 1)
    )
    if query:
        statement = statement.where(PasswordIdentity.email.icontains(query, autoescape=True))
    if cursor:
        statement = statement.where(Membership.id > cursor)
    if department_id:
        statement = statement.where(
            Membership.id.in_(
                select(MemberDepartment.membership_id).where(
                    MemberDepartment.tenant_id == tenant_id,
                    MemberDepartment.department_id == department_id,
                )
            )
        )
    rows = db.execute(statement).all()
    assignments = defaultdict(list)
    member_ids = [member.id for member, _, _ in rows[:limit]]
    for member_id, department_id in db.execute(
        select(MemberDepartment.membership_id, MemberDepartment.department_id)
        .where(MemberDepartment.tenant_id == tenant_id, MemberDepartment.membership_id.in_(member_ids))
        .order_by(MemberDepartment.department_id)
    ):
        assignments[member_id].append(department_id)
    return MemberDirectory(
        tenant_name=tenant.name,
        viewer_membership_id=actor.id,
        items=[
            DirectoryMember(
                id=member.id,
                role=member.role,
                status=member.status,
                department_ids=assignments[member.id],
                email=email,
                account_disabled=disabled_at is not None,
            )
            for member, email, disabled_at in rows[:limit]
        ],
        next_cursor=rows[limit - 1][0].id if len(rows) > limit else None,
    )


def transfer_admin(db: Session, tenant_id: UUID, actor_id: UUID, target_id: UUID, request_id: str) -> MemberView:
    tenant = get_tenant(db, tenant_id, lock=True)
    actor = require_member(db, tenant, actor_id, MANAGE_MEMBERS)
    target = db.get(Membership, target_id)
    if target is None or target.tenant_id != tenant_id:
        raise ApiError(404, "membership_not_found", "Membership not found")
    if (
        target.id == actor.id
        or target.status != "active"
        or db.get_one(User, target.user_id, with_for_update=True).disabled_at
    ):
        raise ApiError(409, "invalid_admin_successor", "Choose another active enterprise member")
    target.role = "admin"
    actor.role = "employee"
    audit(db, tenant_id, actor_id, "admin", "membership.admin_transferred", target.id, request_id)
    return member_view(db, target)
