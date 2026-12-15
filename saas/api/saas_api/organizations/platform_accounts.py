"""Manage SaaS account availability and query platform audit history."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints
from sqlalchemy import select, tuple_, update
from sqlalchemy.orm import Session

from ..auth.browser_models import DesktopAuthorization
from ..errors import ApiError
from ..models import AuthSession, PasswordIdentity, User
from .management import AuditView, audit, require_operator
from .models import AuditEvent, Membership, PlatformRole, Tenant


class UserStatus(BaseModel):
    status: Literal["active", "disabled"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)] | None = None


class UserView(BaseModel):
    id: UUID
    email: str
    status: Literal["active", "disabled"]
    tenant_id: UUID | None
    tenant_name: str | None
    operator: bool
    created_at: datetime


class UserPage(BaseModel):
    items: list[UserView]
    next_cursor: UUID | None


class AuditPage(BaseModel):
    items: list[AuditView]
    next_cursor: UUID | None


def account_rows():
    return (
        select(
            User,
            PasswordIdentity.email,
            Tenant.id.label("tenant_id"),
            Tenant.name.label("tenant_name"),
            PlatformRole.user_id.label("operator"),
        )
        .join(PasswordIdentity, PasswordIdentity.user_id == User.id)
        .outerjoin(Membership, (Membership.user_id == User.id) & (Membership.status == "active"))
        .outerjoin(Tenant, Tenant.id == Membership.tenant_id)
        .outerjoin(PlatformRole, (PlatformRole.user_id == User.id) & (PlatformRole.role == "operator"))
    )


def user_view(row) -> UserView:
    user, email, tenant_id, tenant_name, operator = row
    return UserView(
        id=user.id,
        email=email,
        status="disabled" if user.disabled_at else "active",
        operator=operator is not None,
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        created_at=user.created_at,
    )


def list_users(db: Session, actor: UUID, query: str, cursor: UUID | None, limit: int) -> UserPage:
    require_operator(db, actor)
    statement = account_rows().order_by(User.id).limit(limit + 1)
    if query:
        statement = statement.where(PasswordIdentity.email.icontains(query, autoescape=True))
    if cursor:
        statement = statement.where(User.id > cursor)
    rows = db.execute(statement).all()
    return UserPage(
        items=[user_view(row) for row in rows[:limit]],
        next_cursor=rows[limit - 1][0].id if len(rows) > limit else None,
    )


def change_user_status(db: Session, actor: UUID, user_id: UUID, body: UserStatus, request_id: str) -> UserView:
    require_operator(db, actor)
    # Login, password recovery and desktop exchange already lock the identity before issuing credentials.
    identity = db.get(PasswordIdentity, user_id, with_for_update=True)
    if identity is None:
        raise ApiError(404, "user_not_found", "Account not found")
    if db.get(PlatformRole, (user_id, "operator")) is not None:
        raise ApiError(409, "operator_protected", "Platform operator access cannot be changed here")
    user = db.get_one(User, user_id, with_for_update=True)
    disabling = body.status == "disabled"
    if disabling != (user.disabled_at is not None):
        now = datetime.now(UTC)
        user.disabled_at = now if disabling else None
        if disabling:
            db.execute(
                update(AuthSession)
                .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now, revocation_reason="account_disabled")
            )
            db.execute(
                update(DesktopAuthorization)
                .where(DesktopAuthorization.user_id == user_id, DesktopAuthorization.code_digest.is_not(None))
                .values(code_digest=None)
            )
        action = "account.disabled" if disabling else "account.enabled"
        audit(db, None, actor, "operator", action, user_id, request_id, reason=body.reason)
    return user_view(db.execute(account_rows().where(User.id == user_id)).one())


def platform_audit(
    db: Session,
    actor: UUID,
    tenant_id: UUID | None,
    object_id: UUID | None,
    cursor: UUID | None,
    limit: int,
) -> AuditPage:
    require_operator(db, actor)
    statement = select(AuditEvent).where(AuditEvent.actor_role == "operator")
    if tenant_id:
        statement = statement.where(AuditEvent.tenant_id == tenant_id)
    if object_id:
        statement = statement.where(AuditEvent.object_id == object_id)
    if cursor:
        boundary = db.get(AuditEvent, cursor)
        if boundary is None or boundary.actor_role != "operator":
            raise ApiError(422, "invalid_cursor", "Invalid audit cursor")
        statement = statement.where(tuple_(AuditEvent.occurred_at, AuditEvent.id) < (boundary.occurred_at, boundary.id))
    rows = db.scalars(statement.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc()).limit(limit + 1)).all()
    return AuditPage(
        items=[AuditView.model_validate(row, from_attributes=True) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )
