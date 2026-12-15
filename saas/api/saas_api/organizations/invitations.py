"""Issue, prove mailbox control, and redeem an enterprise invitation."""

from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from smtplib import SMTPException
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..auth.recovery import RecoveryMail
from ..auth.schemas import Account, RecoveryRequest, Token
from ..auth.service import AuthService, digest
from ..errors import ApiError
from ..models import PasswordIdentity
from .context import DepartmentView
from .management import audit, checked_departments, get_tenant, require_member
from .models import Department, Invitation, InvitationDepartment, InvitationResend, MemberDepartment, Membership, Tenant

INVITATION_TTL = timedelta(days=7)
INVITATION_PERMISSION = "tenant.invitations.manage"


class InviteEmployee(RecoveryRequest):
    department_ids: Annotated[set[UUID], Field(max_length=20)] = Field(default_factory=set)


class InvitationCode(BaseModel):
    code: Token


class InvitationView(BaseModel):
    id: UUID
    tenant_id: UUID
    tenant_name: str
    role: Literal["admin", "employee"]
    departments: list[DepartmentView]
    expires_at: datetime
    delivery: Literal["pending", "sent", "failed"]
    status: Literal["pending", "accepted", "revoked", "expired"]
    membership_id: UUID | None = None


class ManagedInvitation(InvitationView):
    email: str


class ManagedInvitations(BaseModel):
    tenant_name: str
    items: list[ManagedInvitation]
    next_cursor: UUID | None


def missing_invitation() -> ApiError:
    return ApiError(404, "invitation_not_found", "Invitation not found")


def create_invitation(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    actor_role: str,
    email: str,
    role: str,
    key: str,
    request_id: str,
    departments: tuple[UUID, ...] = (),
) -> tuple[Invitation, str]:
    code = token_urlsafe(32)
    invite = Invitation(
        id=uuid4(),
        tenant_id=tenant_id,
        created_by=actor_id,
        email=email,
        role=role,
        code_digest=digest(code),
        request_key=key,
        expires_at=datetime.now(UTC) + INVITATION_TTL,
    )
    db.add(invite)
    db.flush()
    db.add_all(
        InvitationDepartment(tenant_id=tenant_id, invitation_id=invite.id, department_id=department_id)
        for department_id in departments
    )
    audit(db, tenant_id, actor_id, actor_role, "invitation.created", invite.id, request_id)
    return invite, code


def invitation_departments(db: Session, invitation: Invitation) -> list[Department]:
    return list(
        db.scalars(
            select(Department)
            .join(
                InvitationDepartment,
                (InvitationDepartment.tenant_id == Department.tenant_id)
                & (InvitationDepartment.department_id == Department.id),
            )
            .where(
                InvitationDepartment.tenant_id == invitation.tenant_id,
                InvitationDepartment.invitation_id == invitation.id,
            )
            .order_by(Department.name, Department.id)
        )
    )


def invitation_status(invitation: Invitation) -> Literal["pending", "accepted", "revoked", "expired"]:
    if invitation.membership_id:
        status = "accepted"
    elif invitation.revoked_at:
        status = "revoked"
    elif invitation.expires_at <= datetime.now(UTC):
        status = "expired"
    else:
        status = "pending"
    return status


def view(db: Session, invitation: Invitation, tenant: Tenant) -> InvitationView:
    return InvitationView(
        id=invitation.id,
        tenant_id=tenant.id,
        tenant_name=tenant.name,
        role=invitation.role,
        departments=[DepartmentView(id=dept.id, name=dept.name) for dept in invitation_departments(db, invitation)],
        expires_at=invitation.expires_at,
        delivery=invitation.delivery,
        status=invitation_status(invitation),
        membership_id=invitation.membership_id,
    )


def usable(invitation: Invitation, tenant: Tenant) -> None:
    if invitation.revoked_at or invitation.expires_at <= datetime.now(UTC):
        raise ApiError(410, "invitation_unavailable", "The invitation has expired or been withdrawn")
    if tenant.status != "active":
        raise ApiError(403, "tenant_unavailable", "The enterprise is suspended")


def check_recipient(db: Session, invitation: Invitation | None, account: Account, code: str) -> Invitation:
    if invitation is None or invitation.email != account.email or invitation.code_digest != digest(code):
        raise missing_invitation()
    if invitation.membership_id and db.get_one(Membership, invitation.membership_id).user_id != account.id:
        raise missing_invitation()
    return invitation


class Invitations:
    def __init__(self, auth: AuthService, mail: RecoveryMail | None):
        self.sessions = auth.sessions
        self.mail = mail

    def list_for(self, account: Account) -> list[InvitationView]:
        with self.sessions() as db:
            identity = db.get_one(PasswordIdentity, account.id)
            if identity.verified_at is None:
                return []
            rows = db.execute(
                select(Invitation, Tenant)
                .join(Tenant)
                .where(
                    Invitation.email == account.email,
                    Invitation.revoked_at.is_(None),
                    Invitation.expires_at > datetime.now(UTC),
                    Invitation.membership_id.is_(None),
                    Tenant.status == "active",
                )
                .order_by(Invitation.created_at.desc(), Invitation.id)
                .limit(50)
            )
            return [view(db, invitation, tenant) for invitation, tenant in rows]

    def for_manager(self, actor: Account, tenant_id: UUID, cursor: UUID | None, limit: int) -> ManagedInvitations:
        with self.sessions() as db:
            tenant = get_tenant(db, tenant_id, lock=False)
            require_member(db, tenant, actor.id, INVITATION_PERMISSION)
            statement = select(Invitation).where(Invitation.tenant_id == tenant.id, Invitation.role == "employee")
            if cursor:
                statement = statement.where(Invitation.id > cursor)
            rows = db.scalars(statement.order_by(Invitation.id).limit(limit + 1)).all()
            return ManagedInvitations(
                tenant_name=tenant.name,
                items=[
                    ManagedInvitation(**view(db, invite, tenant).model_dump(), email=invite.email)
                    for invite in rows[:limit]
                ],
                next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            )

    def preview(self, account: Account, code: str) -> InvitationView:
        with self.sessions() as db:
            invite = db.scalar(select(Invitation).where(Invitation.code_digest == digest(code)))
            invite = check_recipient(db, invite, account, code)
            tenant = get_tenant(db, invite.tenant_id, lock=False)
            if invite.membership_id is None:
                usable(invite, tenant)
            return view(db, invite, tenant)

    def issue(
        self, actor: Account, tenant_id: UUID, payload: InviteEmployee, key: str, request_id: str
    ) -> InvitationView:
        with self.sessions.begin() as db:
            tenant = get_tenant(db, tenant_id, lock=True)
            manager = require_member(db, tenant, actor.id, INVITATION_PERMISSION)
            previous = db.scalar(
                select(Invitation).where(
                    Invitation.tenant_id == tenant_id,
                    Invitation.created_by == actor.id,
                    Invitation.request_key == key,
                )
            )
            if previous is not None:
                if (
                    previous.email != payload.email
                    or {d.id for d in invitation_departments(db, previous)} != payload.department_ids
                ):
                    raise ApiError(409, "idempotency_conflict", "The request key is in use for another invitation")
                return view(db, previous, tenant)
            if self.mail is None:
                raise ApiError(503, "invitation_mail_unavailable", "Invitation mail is temporarily unavailable")
            departments = checked_departments(db, tenant_id, payload.department_ids)
            invite, code = create_invitation(
                db,
                tenant_id,
                actor.id,
                manager.role,
                payload.email,
                "employee",
                key,
                request_id,
                tuple(departments),
            )
            invite_id = invite.id
        return self.send(invite_id, payload.email, code)

    def send(self, invite_id: UUID, email: str, code: str) -> InvitationView:
        assert self.mail is not None
        delivery = "sent"
        try:
            self.mail.deliver(
                email,
                "Join your enterprise in Zeroth AI",
                f"Sign in at {self.mail.origin}/join with this email address.\n"
                f"Invitation code: {code}\nThe code expires after 7 days.\n",
            )
        except (SMTPException, OSError):
            delivery = "failed"
        with self.sessions.begin() as db:
            db.execute(
                update(Invitation)
                .where(
                    Invitation.id == invite_id,
                    Invitation.code_digest == digest(code),
                )
                .values(delivery=delivery)
            )
            invite = db.get_one(Invitation, invite_id)
            return view(db, invite, get_tenant(db, invite.tenant_id, lock=False))

    def prepare_resend(
        self,
        db: Session,
        tenant: Tenant,
        invite: Invitation,
        actor_id: UUID,
        actor_role: str,
        key: str,
        request_id: str,
    ) -> str | None:
        if db.get(InvitationResend, (invite.id, key)) is not None:
            return None
        if invite.membership_id is not None or invite.revoked_at is not None or tenant.status != "active":
            raise ApiError(409, "invitation_cannot_resend", "This invitation cannot be resent")
        if self.mail is None:
            raise ApiError(503, "invitation_mail_unavailable", "Invitation mail is temporarily unavailable")
        if any(not department.active for department in invitation_departments(db, invite)):
            raise ApiError(409, "department_unavailable", "An invited department is no longer available")
        now = datetime.now(UTC)
        last_resend = db.scalar(
            select(func.max(InvitationResend.requested_at)).where(
                InvitationResend.invitation_id == invite.id,
            )
        )
        if invite.delivery == "pending" and now - (last_resend or invite.created_at) < timedelta(seconds=30):
            raise ApiError(409, "invitation_sending", "Mail delivery is running. Refresh and try again shortly.")
        code = token_urlsafe(32)
        invite.code_digest, invite.expires_at, invite.delivery = digest(code), now + INVITATION_TTL, "pending"
        db.add(InvitationResend(invitation_id=invite.id, request_key=key, requested_at=now))
        audit(db, tenant.id, actor_id, actor_role, "invitation.resent", invite.id, request_id)
        return code

    def resend_employee(
        self, actor: Account, tenant_id: UUID, invite_id: UUID, key: str, request_id: str
    ) -> InvitationView:
        with self.sessions.begin() as db:
            tenant = get_tenant(db, tenant_id, lock=True)
            manager = require_member(db, tenant, actor.id, INVITATION_PERMISSION)
            invite = db.get(Invitation, invite_id, with_for_update=True)
            if invite is None or invite.tenant_id != tenant.id or invite.role != "employee":
                raise missing_invitation()
            code = self.prepare_resend(db, tenant, invite, actor.id, manager.role, key, request_id)
            if code is None:
                return view(db, invite, tenant)
            email = invite.email
        return self.send(invite_id, email, code)

    def revoke(self, actor: Account, tenant_id: UUID, invite_id: UUID, request_id: str) -> InvitationView:
        with self.sessions.begin() as db:
            tenant = get_tenant(db, tenant_id, lock=True)
            manager = require_member(db, tenant, actor.id, INVITATION_PERMISSION)
            invite = db.get(Invitation, invite_id, with_for_update=True)
            if invite is None or invite.tenant_id != tenant_id or invite.role != "employee":
                raise missing_invitation()
            if invite.membership_id is not None:
                raise ApiError(409, "invitation_accepted", "The invitation was already accepted")
            if invite.revoked_at is None:
                invite.revoked_at = datetime.now(UTC)
                audit(db, tenant_id, actor.id, manager.role, "invitation.revoked", invite.id, request_id)
            return view(db, invite, tenant)

    def accept(self, account: Account, invite_id: UUID, code: str, request_id: str) -> InvitationView:
        with self.sessions.begin() as db:
            # Serialize all offers for one recipient, including simultaneous accepts in different enterprises.
            identity = db.get_one(PasswordIdentity, account.id, with_for_update=True)
            candidate = check_recipient(db, db.get(Invitation, invite_id), account, code)
            tenant = get_tenant(db, candidate.tenant_id, lock=True)
            invite = check_recipient(
                db,
                db.get(Invitation, invite_id, with_for_update=True, populate_existing=True),
                account,
                code,
            )
            if invite.membership_id is not None:
                return view(db, invite, tenant)
            usable(invite, tenant)
            departments = invitation_departments(db, invite)
            if any(not department.active for department in departments):
                raise ApiError(409, "department_unavailable", "An invited department is no longer available")
            existing = db.scalar(
                select(Membership.id).where(Membership.user_id == account.id, Membership.status == "active")
            )
            if existing:
                raise ApiError(409, "active_membership_exists", "This account already belongs to an enterprise")
            membership = Membership(id=uuid4(), tenant_id=tenant.id, user_id=account.id, role=invite.role)
            db.add(membership)
            db.flush()
            db.add_all(
                MemberDepartment(
                    tenant_id=tenant.id,
                    membership_id=membership.id,
                    department_id=department.id,
                )
                for department in departments
            )
            invite.membership_id = membership.id
            identity.verified_at = identity.verified_at or datetime.now(UTC)
            audit(db, tenant.id, account.id, invite.role, "membership.joined", membership.id, request_id)
            return view(db, invite, tenant)
