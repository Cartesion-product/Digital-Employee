"""Current payer's store, membership, recoverable orders and credit lots."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth.schemas import Account
from .credits_models import CreditLot
from .memberships import MembershipView, membership_history
from .orders import (
    OrderView, ProductView, beneficiary, catalog, history, owned_order,
    payment_simulation_enabled,
)


class LotView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    source_type: str
    original_units: int
    remaining_units: int
    expires_at: datetime | None
    created_at: datetime
    expired: bool


class PurchaseSummary(BaseModel):
    buyer_id: UUID
    account_id: UUID
    tenant_id: UUID | None
    beneficiary: str
    test_payment: bool
    products: list[ProductView]
    orders: list[OrderView]
    membership: MembershipView | None
    lots: list[LotView]


def purchase_summary(
    db: Session, actor: Account, tenant_id: UUID | None, order_id: UUID | None = None
) -> PurchaseSummary:
    account_id, name = beneficiary(db, actor, tenant_id)
    now = datetime.now(UTC)
    orders = history(db, actor, account_id, recover=True)
    if order_id:
        focused = owned_order(db, actor, tenant_id, order_id)
        orders = [focused, *(row for row in orders if row.id != focused.id)]
    lots = db.scalars(
        select(CreditLot)
        .where(CreditLot.account_id == account_id)
        .order_by(CreditLot.created_at.desc(), CreditLot.id.desc())
        .limit(50)
    )
    memberships = membership_history(db, account_id, now, limit=1)
    return PurchaseSummary(
        buyer_id=actor.id,
        account_id=account_id,
        tenant_id=tenant_id,
        beneficiary=name,
        test_payment=payment_simulation_enabled(),
        products=list(db.scalars(catalog(tenant_id))),
        orders=orders,
        membership=memberships[0] if memberships else None,
        lots=[
            LotView(
                id=lot.id, source_type=lot.source_type, original_units=lot.original_units,
                remaining_units=lot.remaining_units, expires_at=lot.expires_at,
                created_at=lot.created_at, expired=lot.expires_at is not None and lot.expires_at <= now,
            )
            for lot in lots
        ],
    )
