"""Server-priced orders and signed test payments. All writes share the caller's transaction."""

import hmac
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .auth.schemas import Account
from .credits_models import CreditAccount
from .errors import ApiError
from .order_models import FulfillmentEvent, PaymentCallbackFailure, PaymentReceipt, PaymentReplay, PurchaseOrder
from .organizations.management import get_tenant, require_member
from .product_models import PlatformProduct


class ProductView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    sku: str
    version: int
    name: str
    description: str
    kind: str
    audience: str
    currency: str
    price_amount: Decimal
    credit_units: int
    gift_units: int
    duration_days: int


class OrderView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    buyer_id: UUID
    account_id: UUID
    tenant_id: UUID | None
    beneficiary: str
    snapshot: ProductView
    payment_id: UUID
    amount: Decimal
    currency: str
    payment_status: str
    fulfillment_status: str
    created_at: datetime
    paid_at: datetime | None


class Checkout(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: UUID
    request_key: UUID
    tenant_id: UUID | None = None


class PaymentNotice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: UUID
    event_id: UUID
    payment_id: UUID
    result: Literal["paid", "cancelled"]
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    currency: str = Field(pattern="^[A-Z]{3}$")


def payment_configured() -> bool:
    return len(os.getenv("SAAS_TEST_PAYMENT_KEY", "").strip()) >= 32


def payment_simulation_enabled() -> bool:
    return payment_configured() and os.getenv("SAAS_TEST_PAYMENT_MODE") == "1"


def _signature(payload: bytes) -> str:
    if not payment_configured():
        raise ApiError(503, "payments_disabled", "测试支付暂未开启。")
    return hmac.digest(
        os.environ["SAAS_TEST_PAYMENT_KEY"].encode(), payload, "sha256"
    ).hex()


def beneficiary(
    db: Session, actor: Account, tenant_id: UUID | None, *, lock: bool = False
):
    if tenant_id:
        tenant = get_tenant(db, tenant_id, lock=lock)
        require_member(db, tenant, actor.id, "tenant.purchase")
        owner = CreditAccount.tenant_id == tenant.id
        name = tenant.name
    else:
        owner = CreditAccount.personal_workspace_id == actor.personal_workspace_id
        name = actor.email
    statement = select(CreditAccount.id).where(owner)
    account_id = db.scalar(statement.with_for_update() if lock else statement)
    if not account_id:
        raise ApiError(503, "credit_account_unavailable", "积分账户暂不可用。")
    return account_id, name


def catalog(tenant_id: UUID | None):
    space = "enterprise" if tenant_id else "personal"
    return (
        select(PlatformProduct)
        .where(
            PlatformProduct.status == "published",
            PlatformProduct.audience.in_(("both", space)),
        )
        .order_by(PlatformProduct.kind, PlatformProduct.sku)
    )


def checkout(db: Session, actor: Account, body: Checkout) -> PurchaseOrder:
    account_id, name = beneficiary(db, actor, body.tenant_id, lock=True)
    prior = db.scalar(
        select(PurchaseOrder).where(
            PurchaseOrder.buyer_id == actor.id,
            PurchaseOrder.request_key == body.request_key,
        )
    )
    if prior:
        if prior.product_id != body.product_id or prior.account_id != account_id:
            raise ApiError(409, "order_key_conflict", "下单请求已用于其他商品或账户。")
        return prior
    if not payment_configured():
        raise ApiError(503, "payments_disabled", "测试支付暂未开启。")
    product = db.scalar(
        catalog(body.tenant_id)
        .where(PlatformProduct.id == body.product_id)
        .with_for_update(read=True)
    )
    if product is None:
        raise ApiError(
            409,
            "product_unavailable",
            "商品已下架、已更新或不适用于此账户，请重新选购。",
        )
    result = db.scalar(
        insert(PurchaseOrder)
        .values(
            buyer_id=actor.id,
            account_id=account_id,
            tenant_id=body.tenant_id,
            beneficiary=name,
            request_key=body.request_key,
            product_id=product.id,
            snapshot=ProductView.model_validate(product).model_dump(mode="json"),
            currency=product.currency,
            amount=product.price_amount,
        )
        .on_conflict_do_nothing(constraint="uq_order_buyer_request")
        .returning(PurchaseOrder)
    )
    if result is None:
        raise ApiError(409, "order_key_conflict", "下单请求已用于其他账户。")
    return result


def history(db: Session, actor: Account, account_id: UUID, *, recover: bool = False):
    query = (
        select(PurchaseOrder)
        .where(
            PurchaseOrder.buyer_id == actor.id, PurchaseOrder.account_id == account_id
        )
        .order_by(PurchaseOrder.created_at.desc(), PurchaseOrder.id.desc())
    )
    recent = query.limit(50)
    if recover:
        # Unfinished payments must survive a restart even after 50 newer orders.
        recent_ids = recent.with_only_columns(PurchaseOrder.id)
        recent = query.where(
            PurchaseOrder.id.in_(recent_ids)
            | (PurchaseOrder.payment_status == "pending")
            | PurchaseOrder.fulfillment.has(FulfillmentEvent.status == "pending")
        )
    return db.scalars(recent).all()


def owned_order(
    db: Session,
    actor: Account,
    tenant_id: UUID | None,
    order_id: UUID,
    *,
    lock: bool = False,
) -> PurchaseOrder:
    account_id, _ = beneficiary(db, actor, tenant_id, lock=lock)
    query = select(PurchaseOrder).where(
        PurchaseOrder.id == order_id,
        PurchaseOrder.buyer_id == actor.id,
        PurchaseOrder.account_id == account_id,
    )
    order = db.scalar(query.with_for_update() if lock else query)
    if not order:
        raise ApiError(404, "order_not_found", "当前空间没有这笔订单。")
    return order


def verify_payment(payload: bytes, signature: str) -> PaymentNotice:
    if not hmac.compare_digest(_signature(payload).encode(), signature.encode()):
        raise ApiError(403, "invalid_signature", "支付通知验签失败。")
    try:
        return PaymentNotice.model_validate_json(payload)
    except ValidationError:
        raise ApiError(422, "invalid_payment", "支付通知格式错误。") from None


def receive_payment(db: Session, notice: PaymentNotice, request_id: str) -> PurchaseOrder:
    """Apply a verified payment exactly once, even across a server restart."""
    order = db.get(
        PurchaseOrder, notice.order_id, with_for_update=True, populate_existing=True
    )
    if order is None or order.payment_id != notice.payment_id:
        raise ApiError(404, "payment_not_found", "无法匹配订单和渠道流水。")
    if order.amount != notice.amount or order.currency != notice.currency:
        raise ApiError(409, "payment_mismatch", "支付金额或币种与订单不符。")
    inserted = db.scalar(
        insert(PaymentReceipt)
        .values(order_id=order.id, event_id=notice.event_id, result=notice.result, request_id=request_id)
        .on_conflict_do_nothing()
        .returning(PaymentReceipt.event_id)
    )
    if not inserted:
        receipt = db.get(PaymentReceipt, notice.event_id)
        if receipt.order_id != order.id or receipt.result != notice.result:
            raise ApiError(409, "event_conflict", "通知编号已用于不同的支付事件。")
        db.execute(
            insert(PaymentReplay)
            .values(event_id=notice.event_id, repeats=1, request_id=request_id)
            .on_conflict_do_update(
                index_elements=[PaymentReplay.event_id],
                set_={"repeats": PaymentReplay.repeats + 1, "request_id": request_id,
                      "last_received_at": func.clock_timestamp()},
            )
        )
        return order
    # A confirmed settlement outranks a cancellation, regardless of delivery order.
    if order.payment_status != "paid" and notice.result == "paid":
        order.payment_status = "paid"
        order.paid_at = datetime.now(UTC)
        order.fulfillment = FulfillmentEvent(order_id=order.id, status="pending")
    elif order.payment_status == "pending":
        order.payment_status = "cancelled"
    db.flush()
    return order


def record_rejected_payment(
    db: Session, notice: PaymentNotice, outcome_code: str, request_id: str
) -> None:
    if outcome_code not in {"payment_not_found", "payment_mismatch", "event_conflict"}:
        return
    db.add(
        PaymentCallbackFailure(
            event_id=notice.event_id,
            order_id=notice.order_id,
            payment_id=notice.payment_id,
            result=notice.result,
            amount=notice.amount,
            currency=notice.currency,
            outcome_code=outcome_code,
            request_id=request_id,
        )
    )


def simulate(
    db: Session,
    actor: Account,
    tenant_id: UUID | None,
    order_id: UUID,
    result: Literal["paid", "cancelled"],
    request_id: str,
):
    if not payment_simulation_enabled():
        raise ApiError(503, "payments_disabled", "测试支付模拟暂未开启。")
    order = owned_order(db, actor, tenant_id, order_id, lock=True)
    if order.payment_status != "pending":
        return order
    payload = (
        PaymentNotice(
            order_id=order.id,
            payment_id=order.payment_id,
            event_id=uuid4(),
            amount=order.amount,
            currency=order.currency,
            result=result,
        )
        .model_dump_json()
        .encode()
    )
    return receive_payment(db, verify_payment(payload, _signature(payload)), request_id)
