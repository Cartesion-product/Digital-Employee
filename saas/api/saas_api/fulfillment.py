"""Idempotently turn confirmed purchases into credit lots and membership cycles."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from .auth.schemas import Account
from .credits import grant_credits, units_to_points
from .credits_models import CreditAccount, CreditLedgerEntry
from .errors import ApiError
from .membership_models import MembershipCreditCycle, MembershipSubscription
from .order_models import FulfillmentEvent, PaymentReceipt, PurchaseOrder
from .orders import ProductView
from .organizations.management import get_tenant, require_member
from .refund_models import PurchaseRefundReview

logger = logging.getLogger(__name__)


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _grant_cycle(
    db,
    subscription: MembershipSubscription,
    cycle: MembershipCreditCycle,
    now: datetime,
) -> None:
    if cycle.status == "issued":
        return
    entry = grant_credits(
        db,
        subscription.account_id,
        units_to_points(cycle.gift_units),
        source_type="membership_gift",
        source_key=f"{subscription.id}:{cycle.period}",
        idempotency_key=f"membership-gift:{subscription.id}:{cycle.period}",
        expires_at=cycle.period_end,
        actor_id=subscription.buyer_id,
        request_id=cycle.order_id.hex,
    )
    cycle.credit_entry_id = entry.id
    cycle.status = "issued"
    cycle.issued_at = now


def _membership_cycle(db, order: PurchaseOrder, item: ProductView, now: datetime) -> None:
    account = db.scalar(
        select(CreditAccount).where(CreditAccount.id == order.account_id).with_for_update()
    )
    if account is None:
        raise ApiError(404, "credit_account_not_found", "找不到积分账户。")
    subscription = db.scalar(
        select(MembershipSubscription)
        .where(
            MembershipSubscription.account_id == order.account_id,
            MembershipSubscription.status.in_(("active", "cancelled")),
        )
        .with_for_update()
    )
    paid_at = _utc(order.paid_at)
    if subscription is not None and subscription.product_sku != item.sku:
        raise ApiError(
            409,
            "membership_conflict",
            "当前账户已有另一项有效会员权益，请到期后再购买。",
        )

    if subscription is not None and paid_at > _utc(subscription.current_period_end):
        subscription.status = "expired"
        subscription.updated_at = now
        subscription = None

    if subscription is None:
        # A delayed fulfillment starts the paid term when it can be delivered.
        period_start = now
        period = 1
        subscription = MembershipSubscription(
            account_id=order.account_id,
            tenant_id=order.tenant_id,
            buyer_id=order.buyer_id,
            product_sku=item.sku,
            snapshot=item.model_dump(mode="json"),
            status="active",
            current_period=period,
            current_period_start=period_start,
            current_period_end=period_start + timedelta(days=item.duration_days),
            updated_at=now,
        )
        db.add(subscription)
        db.flush()
    else:
        # The same account row serializes paid renewals across multiple orders.
        period = subscription.current_period + 1
        period_start = max(_utc(subscription.current_period_end), now)
        subscription.status = "active"
        subscription.current_period = period
        subscription.current_period_start = period_start
        subscription.current_period_end = period_start + timedelta(days=item.duration_days)
        subscription.cancelled_at = None
        subscription.snapshot = item.model_dump(mode="json")
        subscription.updated_at = now

    cycle = MembershipCreditCycle(
        subscription_id=subscription.id,
        period=period,
        order_id=order.id,
        period_start=period_start,
        period_end=subscription.current_period_end,
        gift_units=item.gift_units,
        status="scheduled",
    )
    db.add(cycle)
    db.flush()
    if cycle.period_start <= now:
        _grant_cycle(db, subscription, cycle, now)


def _fulfill_order(db, order: PurchaseOrder, now: datetime) -> None:
    item = ProductView.model_validate(order.snapshot)
    if item.kind == "credit_pack":
        expires_at = now + timedelta(days=item.duration_days)
        if item.credit_units:
            grant_credits(
                db,
                order.account_id,
                units_to_points(item.credit_units),
                source_type="purchase_package",
                source_key=str(order.id),
                idempotency_key=f"order-package:{order.id}",
                expires_at=expires_at,
                actor_id=order.buyer_id,
                request_id=order.request_key.hex,
            )
        if item.gift_units:
            grant_credits(
                db,
                order.account_id,
                units_to_points(item.gift_units),
                source_type="purchase_gift",
                source_key=str(order.id),
                idempotency_key=f"order-gift:{order.id}",
                expires_at=expires_at,
                actor_id=order.buyer_id,
                request_id=order.request_key.hex,
            )
    elif item.kind == "monthly_membership":
        _membership_cycle(db, order, item, now)
    else:
        raise ApiError(409, "unsupported_benefit", "商品权益类型暂不支持发放。")


def _record_failure(
    session_factory,
    order_id: UUID,
    now: datetime,
    *,
    status: str,
    code: str,
) -> None:
    try:
        with session_factory.begin() as db:
            event = db.scalar(
                select(FulfillmentEvent)
                .where(
                    FulfillmentEvent.order_id == order_id,
                    FulfillmentEvent.status == "pending",
                )
                .with_for_update(skip_locked=True)
            )
            if event is not None:
                event.status = status
                event.attempts += 1
                event.last_error = code[:64]
                event.updated_at = now
    except SQLAlchemyError:
        logger.exception("Could not record a failed order fulfillment")


def blocked_by_refund(order_id):
    return exists().where(
        PurchaseRefundReview.order_id == order_id,
        PurchaseRefundReview.status.in_(("review", "credits_reversed")),
    )


def paid_receipt(order_id):
    return exists().where(PaymentReceipt.order_id == order_id, PaymentReceipt.result == "paid")


def retry_fulfillment(db, order_id: UUID) -> None:
    """Requeue only a reviewed, paid order without any delivered benefits."""
    order = db.scalar(select(PurchaseOrder).where(PurchaseOrder.id == order_id).with_for_update())
    event = db.get(FulfillmentEvent, order_id, with_for_update=True, populate_existing=True)
    if order is None or event is None:
        raise ApiError(404, "order_not_found", "找不到此订单或发放记录。")
    if event.status != "review" or order.payment_status != "paid":
        raise ApiError(409, "fulfillment_not_retryable", "订单不在待核对状态。")
    if event.last_error == "refunded_before_fulfillment" or db.scalar(select(blocked_by_refund(order.id))):
        raise ApiError(409, "refund_review_pending", "退款核对中或已退款，禁止发放。")
    if not db.scalar(select(paid_receipt(order.id))):
        raise ApiError(409, "payment_not_confirmed", "未找到有效付款收据。")
    issued = exists().where(
        CreditLedgerEntry.account_id == order.account_id,
        CreditLedgerEntry.source_type.in_(("purchase_gift", "purchase_package")),
        CreditLedgerEntry.source_key == str(order.id),
    )
    if db.scalar(select(issued | exists().where(MembershipCreditCycle.order_id == order.id))):
        raise ApiError(409, "benefit_exists", "订单已有发放记录。")
    event.status = "pending"
    event.updated_at = datetime.now(UTC)


def _claim_order(session_factory, order_id: UUID, now: datetime) -> bool:
    try:
        with session_factory.begin() as db:
            # Refunds, manual retry and the worker lock the order before its event.
            order = db.scalar(
                select(PurchaseOrder)
                .where(PurchaseOrder.id == order_id)
                .with_for_update(skip_locked=True)
            )
            if order is None:
                return False
            event = db.scalar(
                select(FulfillmentEvent)
                .where(
                    FulfillmentEvent.order_id == order_id,
                    FulfillmentEvent.status == "pending",
                )
                .with_for_update(skip_locked=True)
            )
            if event is None:
                return False
            if order.payment_status != "paid" or not db.scalar(select(paid_receipt(order.id))):
                raise ApiError(
                    409, "payment_not_confirmed", "发放事件没有已确认的支付。"
                )
            if db.scalar(select(blocked_by_refund(order.id))):
                return False
            _fulfill_order(db, order, now)
            event.status = "issued"
            event.attempts += 1
            event.last_error = None
            event.updated_at = now
            return True
    except ApiError as exc:
        _record_failure(
            session_factory, order_id, now, status="review", code=exc.code
        )
        return False
    except (DataError, IntegrityError, ProgrammingError):
        logger.exception("Permanent database error during order fulfillment for %s", order_id)
        _record_failure(
            session_factory,
            order_id,
            now,
            status="review",
            code="database_integrity_error",
        )
        return False
    except SQLAlchemyError:
        logger.exception("Temporary database error during order fulfillment for %s", order_id)
        _record_failure(
            session_factory,
            order_id,
            now,
            status="pending",
            code="temporary_database_error",
        )
        return False
    except Exception:
        logger.exception("Unexpected order fulfillment failure for %s", order_id)
        _record_failure(
            session_factory,
            order_id,
            now,
            status="review",
            code="unexpected_fulfillment_error",
        )
        return False


def _issue_due_cycle(session_factory, cycle_id: UUID, now: datetime) -> bool:
    with session_factory.begin() as db:
        # Fulfillment locks the account before the subscription. Keep that order
        # here as well so a renewal and a due-cycle gift cannot deadlock.
        reference = db.execute(
            select(MembershipSubscription.account_id, MembershipCreditCycle.subscription_id)
            .join(
                MembershipCreditCycle,
                MembershipCreditCycle.subscription_id == MembershipSubscription.id,
            )
            .where(
                MembershipCreditCycle.id == cycle_id,
                MembershipCreditCycle.status == "scheduled",
                MembershipCreditCycle.period_start <= now,
            )
        ).first()
        if reference is None:
            return False
        account = db.scalar(
            select(CreditAccount)
            .where(CreditAccount.id == reference.account_id)
            .with_for_update()
        )
        if account is None:
            raise ApiError(404, "credit_account_not_found", "找不到积分账户。")
        subscription = db.scalar(
            select(MembershipSubscription)
            .where(
                MembershipSubscription.id == reference.subscription_id,
                MembershipSubscription.account_id == account.id,
            )
            .with_for_update()
        )
        if subscription is None:
            raise ApiError(409, "membership_not_found", "找不到会员订阅。")
        cycle = db.scalar(
            select(MembershipCreditCycle)
            .where(
                MembershipCreditCycle.id == cycle_id,
                MembershipCreditCycle.status == "scheduled",
                MembershipCreditCycle.period_start <= now,
            )
            .with_for_update(skip_locked=True)
        )
        if cycle is None:
            return False
        if db.scalar(select(blocked_by_refund(cycle.order_id))):
            return False
        if cycle.subscription_id != subscription.id:
            raise ApiError(409, "membership_cycle_conflict", "会员周期发生变化。")
        _grant_cycle(db, subscription, cycle, now)
        subscription.updated_at = now
        return True


def _expire_subscriptions(session_factory, now: datetime, limit: int) -> int:
    with session_factory.begin() as db:
        rows = db.scalars(
            select(MembershipSubscription)
            .where(
                MembershipSubscription.status.in_(("active", "cancelled")),
                MembershipSubscription.current_period_end <= now,
            )
            .order_by(MembershipSubscription.current_period_end)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for subscription in rows:
            subscription.status = "expired"
            subscription.updated_at = now
        return len(rows)


def process_pending_fulfillment(
    session_factory: sessionmaker,
    *,
    now: datetime | None = None,
    limit: int = 25,
) -> int:
    """Retry paid outbox entries, issue due cycles and expire ended terms."""
    current = _utc(now)
    with session_factory() as db:
        order_ids = db.scalars(
            select(FulfillmentEvent.order_id)
            .join(PurchaseOrder, PurchaseOrder.id == FulfillmentEvent.order_id)
            .where(
                FulfillmentEvent.status == "pending",
                PurchaseOrder.payment_status == "paid",
                ~blocked_by_refund(FulfillmentEvent.order_id),
            )
            .order_by(FulfillmentEvent.created_at, FulfillmentEvent.order_id)
            .limit(limit)
        ).all()
    processed = sum(_claim_order(session_factory, order_id, current) for order_id in order_ids)
    with session_factory() as db:
        cycle_ids = db.scalars(
            select(MembershipCreditCycle.id)
            .where(
                MembershipCreditCycle.status == "scheduled",
                MembershipCreditCycle.period_start <= current,
                ~blocked_by_refund(MembershipCreditCycle.order_id),
            )
            .order_by(MembershipCreditCycle.period_start, MembershipCreditCycle.id)
            .limit(limit)
        ).all()
    processed += sum(
        _issue_due_cycle(session_factory, cycle_id, current) for cycle_id in cycle_ids
    )
    return processed + _expire_subscriptions(session_factory, current, limit)


def cancel_subscription(
    db,
    actor: Account,
    account_id: UUID,
    subscription_id: UUID,
    *,
    now: datetime | None = None,
) -> MembershipSubscription:
    current = _utc(now)
    subscription = db.scalar(
        select(MembershipSubscription)
        .where(
            MembershipSubscription.id == subscription_id,
            MembershipSubscription.account_id == account_id,
        )
        .with_for_update()
    )
    if subscription is None:
        raise ApiError(404, "subscription_not_found", "找不到当前账户的会员记录。")
    if subscription.tenant_id is None:
        if subscription.buyer_id != actor.id:
            raise ApiError(404, "subscription_not_found", "找不到当前账户的会员记录。")
    else:
        tenant = get_tenant(db, subscription.tenant_id, lock=False)
        require_member(db, tenant, actor.id, "tenant.purchase")
    if subscription.status == "active":
        if _utc(subscription.current_period_end) <= current:
            subscription.status = "expired"
        else:
            subscription.status = "cancelled"
            subscription.cancelled_at = current
        subscription.updated_at = current
    return subscription
