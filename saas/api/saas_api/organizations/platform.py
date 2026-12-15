"""Provision enterprise accounts and their first administrator."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select

from ..auth.schemas import Account, RecoveryRequest
from ..auth.service import AuthService
from ..errors import ApiError
from ..models import User
from .invitations import Invitations, InvitationView, create_invitation, invitation_status, view
from .management import audit, get_tenant, require_operator
from .models import Invitation, Membership, Tenant, TenantProvision


class OpenTenant(RecoveryRequest):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class TenantSummary(BaseModel):
    id: UUID
    name: str
    status: Literal["active", "suspended"]
    created_at: datetime


class TenantDetail(TenantSummary):
    member_count: int
    suspension_reason: str | None
    first_admin_email: str | None
    first_admin_invitation: InvitationView | None


class TenantPage(BaseModel):
    items: list[TenantSummary]
    next_cursor: UUID | None


def summary(tenant: Tenant) -> TenantSummary:
    return TenantSummary.model_validate(tenant, from_attributes=True)


class Overview(BaseModel):
    total: int
    active: int
    invitations: dict[UUID, str]


class PlatformTenants:
    def __init__(self, auth: AuthService, invitations: Invitations):
        self.sessions = auth.sessions
        self.invitations = invitations

    def list(self, user_id: UUID, query: str, cursor: UUID | None, limit: int) -> TenantPage:
        with self.sessions() as db:
            require_operator(db, user_id)
            statement = select(Tenant).order_by(Tenant.id).limit(limit + 1)
            if query:
                statement = statement.where(Tenant.name.icontains(query, autoescape=True))
            if cursor:
                statement = statement.where(Tenant.id > cursor)
            rows = db.scalars(statement).all()
            return TenantPage(
                items=[summary(tenant) for tenant in rows[:limit]],
                next_cursor=rows[limit - 1].id if len(rows) > limit else None,
            )

    def overview(self, user_id: UUID, page: TenantPage) -> Overview:
        with self.sessions() as db:
            require_operator(db, user_id)
            total, active = db.execute(
                select(func.count(Tenant.id), func.count(Tenant.id).filter(Tenant.status == "active"))
            ).one()
            invitations = db.scalars(
                select(Invitation)
                .join(TenantProvision, TenantProvision.invitation_id == Invitation.id)
                .where(TenantProvision.tenant_id.in_([item.id for item in page.items]))
            )
            return Overview(
                total=total,
                active=active,
                invitations={
                    item.tenant_id: "failed" if item.delivery == "failed" and invitation_status(item) == "pending"
                    else invitation_status(item)
                    for item in invitations
                },
            )

    def detail(self, user_id: UUID, tenant_id: UUID) -> TenantDetail:
        with self.sessions() as db:
            require_operator(db, user_id)
            tenant = get_tenant(db, tenant_id, lock=False)
            member_count = db.scalar(
                select(func.count())
                .select_from(Membership)
                .where(
                    Membership.tenant_id == tenant_id,
                    Membership.status == "active",
                )
            )
            provision = db.scalar(select(TenantProvision).where(TenantProvision.tenant_id == tenant_id))
            invitation = db.get_one(Invitation, provision.invitation_id) if provision else None
            return TenantDetail(
                **summary(tenant).model_dump(),
                member_count=member_count,
                suspension_reason=tenant.suspension_reason,
                first_admin_email=invitation.email if invitation else None,
                first_admin_invitation=view(db, invitation, tenant) if invitation else None,
            )

    def open(self, actor: Account, body: OpenTenant, key: str, request_id: str) -> TenantDetail:
        code = None
        with self.sessions.begin() as db:
            require_operator(db, actor.id)
            # Serialize idempotency keys across API workers for this operator.
            db.get_one(User, actor.id, with_for_update=True)
            provision = db.get(TenantProvision, (actor.id, key))
            if provision:
                invitation = db.get_one(Invitation, provision.invitation_id)
                if provision.initial_name != body.name or invitation.email != body.email:
                    raise ApiError(409, "idempotency_conflict", "This key already opened another enterprise")
                tenant_id = provision.tenant_id
            else:
                if self.invitations.mail is None:
                    raise ApiError(503, "invitation_mail_unavailable", "Invitation mail is temporarily unavailable")
                tenant_id = uuid4()
                db.add(Tenant(id=tenant_id, name=body.name))
                db.flush()
                audit(db, tenant_id, actor.id, "operator", "tenant.created", tenant_id, request_id)
                invitation, code = create_invitation(
                    db,
                    tenant_id,
                    actor.id,
                    "operator",
                    body.email,
                    "admin",
                    key,
                    request_id,
                )
                db.add(
                    TenantProvision(
                        actor_id=actor.id,
                        request_key=key,
                        tenant_id=tenant_id,
                        initial_name=body.name,
                        invitation_id=invitation.id,
                    )
                )
            invite_id = invitation.id
        if code is not None:
            self.invitations.send(invite_id, body.email, code)
        return self.detail(actor.id, tenant_id)

    def resend_admin(self, actor: Account, tenant_id: UUID, key: str, request_id: str) -> InvitationView:
        with self.sessions.begin() as db:
            require_operator(db, actor.id)
            tenant = get_tenant(db, tenant_id, lock=True)
            provision = db.scalar(select(TenantProvision).where(TenantProvision.tenant_id == tenant.id))
            if provision is None:
                raise ApiError(404, "invitation_not_found", "This enterprise has no initial administrator invitation")
            invitation = db.get_one(Invitation, provision.invitation_id, with_for_update=True)
            code = self.invitations.prepare_resend(db, tenant, invitation, actor.id, "operator", key, request_id)
            if code is None:
                return view(db, invitation, tenant)
            invite_id, email = invitation.id, invitation.email
        return self.invitations.send(invite_id, email, code)
