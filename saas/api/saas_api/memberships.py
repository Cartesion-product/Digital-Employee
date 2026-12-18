"""Membership status and renewal cancellation for the authenticated buyer."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth.routes import access_token, bearer
from .auth.schemas import Account
from .auth.service import AuthService
from .errors import ApiError
from .fulfillment import cancel_subscription
from .membership_models import MembershipCreditCycle, MembershipSubscription
from .orders import beneficiary


class MembershipView(BaseModel):
    id: UUID
    account_id: UUID
    tenant_id: UUID | None
    product_sku: str
    status: str
    current_period: int
    current_period_start: datetime
    current_period_end: datetime
    cancelled_at: datetime | None
    gift_units: int | None
    gift_status: str | None
    updated_at: datetime


def _view(db: Session, subscription: MembershipSubscription, now: datetime):
    cycle = db.scalar(
        select(MembershipCreditCycle).where(
            MembershipCreditCycle.subscription_id == subscription.id,
            MembershipCreditCycle.period == subscription.current_period,
        )
    )
    status = subscription.status
    if status in ("active", "cancelled") and subscription.current_period_end <= now:
        status = "expired"
    return MembershipView(
        id=subscription.id,
        account_id=subscription.account_id,
        tenant_id=subscription.tenant_id,
        product_sku=subscription.product_sku,
        status=status,
        current_period=subscription.current_period,
        current_period_start=subscription.current_period_start,
        current_period_end=subscription.current_period_end,
        cancelled_at=subscription.cancelled_at,
        gift_units=cycle.gift_units if cycle else None,
        gift_status=cycle.status if cycle else None,
        updated_at=subscription.updated_at,
    )


def membership_history(db: Session, account_id: UUID, now: datetime, *, limit: int = 50):
    rows = db.scalars(
        select(MembershipSubscription)
        .where(MembershipSubscription.account_id == account_id)
        .order_by(
            MembershipSubscription.current_period_end.desc(),
            MembershipSubscription.created_at.desc(),
        )
        .limit(limit)
    ).all()
    return [_view(db, row, now) for row in rows]


def membership_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/memberships", tags=["memberships"])

    def account_for(
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(access_token(authorization))

    Identity = Annotated[Account, Depends(account_for)]
    TenantId = Annotated[UUID | None, Query(alias="tenant_id")]

    @router.get("", response_model=list[MembershipView])
    def recent(actor: Identity, tenant_id: TenantId = None):
        with auth.sessions() as db:
            account_id, _ = beneficiary(db, actor, tenant_id)
            return membership_history(db, account_id, datetime.now(UTC))

    @router.post("/{subscription_id}/cancel", response_model=MembershipView)
    def cancel(
        actor: Identity,
        subscription_id: UUID,
        tenant_id: TenantId = None,
    ):
        now = datetime.now(UTC)
        with auth.sessions.begin() as db:
            account_id, _ = beneficiary(db, actor, tenant_id, lock=True)
            subscription = cancel_subscription(
                db, actor, account_id, subscription_id, now=now
            )
            db.flush()
            return _view(db, subscription, now)

    return router
