"""Operator controlled refund review and idempotent credit reversal."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth.routes import access_token, bearer
from .auth.schemas import Account
from .auth.service import AuthService
from .credits import reverse_grant
from .credits_models import CreditLedgerEntry
from .errors import ApiError
from .order_models import FulfillmentEvent, PurchaseOrder
from .orders import ProductView
from .organizations.management import audit, require_operator
from .refund_models import PurchaseRefundReview


RefundStatus = Literal["review", "credits_reversed", "rejected"]
RefundAction = Literal["confirm", "reject"]
Channel = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$"
    ),
]
ExternalRefundId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]
RefundReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]


class RefundReviewRequest(BaseModel):
    order_id: UUID
    channel: Channel
    external_refund_id: ExternalRefundId
    refund_amount: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    currency: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=3, max_length=3)
    ]
    reason: RefundReason

    def normalized_currency(self) -> str:
        return self.currency.upper()


class RefundResolutionRequest(BaseModel):
    action: RefundAction
    reason: RefundReason


class RefundReviewView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    order_id: UUID
    channel: str
    external_refund_id: str
    refund_amount: Decimal
    currency: str
    reason: str
    status: RefundStatus
    attempts: int
    last_error: str | None
    opened_by: UUID
    resolved_by: UUID | None
    request_id: str
    resolved_request_id: str | None
    resolution_reason: str | None
    parsed_record: dict
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class RefundReviewPage(BaseModel):
    items: list[RefundReviewView]
    next_cursor: UUID | None


@dataclass
class ResolutionResult:
    review: PurchaseRefundReview
    error: ApiError | None = None


def _utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _now() -> datetime:
    return datetime.now(UTC)


def _review_query(review_id: UUID, *, lock: bool = False):
    query = select(PurchaseRefundReview).where(PurchaseRefundReview.id == review_id)
    return query.with_for_update() if lock else query


def _same_request(review: PurchaseRefundReview, body: RefundReviewRequest) -> bool:
    return (
        review.order_id == body.order_id
        and review.refund_amount == body.refund_amount
        and review.currency == body.normalized_currency()
        and review.reason == body.reason
    )


def _parsed_record(body: RefundReviewRequest, order: PurchaseOrder) -> dict[str, str]:
    """Store normalized business fields, never a channel credential or raw header."""
    return {
        "channel": body.channel,
        "external_refund_id": body.external_refund_id,
        "refund_amount": format(body.refund_amount, "f"),
        "currency": body.normalized_currency(),
        "order_amount": format(order.amount, "f"),
        "order_currency": order.currency,
        "source": "operator_entry",
    }


def open_review(
    db: Session,
    actor_id: UUID,
    body: RefundReviewRequest,
    request_id: str,
) -> PurchaseRefundReview:
    """Open or replay a review keyed by the external channel refund number."""
    require_operator(db, actor_id)
    order = db.scalar(
        select(PurchaseOrder).where(PurchaseOrder.id == body.order_id).with_for_update()
    )
    if order is None:
        raise ApiError(404, "order_not_found", "找不到这笔订单。")
    if order.payment_status != "paid":
        raise ApiError(
            409, "refund_order_not_paid", "只有已确认支付的订单可以进入退款核对。"
        )
    currency = body.normalized_currency()
    if currency != order.currency:
        raise ApiError(409, "refund_currency_mismatch", "退款币种必须与订单币种一致。")
    if body.refund_amount > order.amount:
        raise ApiError(422, "refund_amount_exceeds_order", "退款金额不能超过订单金额。")

    existing = db.scalar(
        select(PurchaseRefundReview)
        .where(
            PurchaseRefundReview.channel == body.channel,
            PurchaseRefundReview.external_refund_id == body.external_refund_id,
        )
        .with_for_update()
    )
    if existing is not None:
        if not _same_request(existing, body):
            raise ApiError(
                409,
                "refund_external_conflict",
                "渠道退款编号已经用于另一笔退款记录。",
            )
        return existing

    reversed_case = db.scalar(
        select(PurchaseRefundReview)
        .where(
            PurchaseRefundReview.order_id == order.id,
            PurchaseRefundReview.status == "credits_reversed",
        )
        .with_for_update()
    )
    if reversed_case is not None:
        raise ApiError(
            409,
            "refund_order_already_reversed",
            "这笔订单已经完成积分冲正。",
        )

    review = PurchaseRefundReview(
        id=uuid4(),
        order_id=order.id,
        channel=body.channel,
        external_refund_id=body.external_refund_id,
        refund_amount=body.refund_amount,
        currency=currency,
        reason=body.reason,
        opened_by=actor_id,
        request_id=request_id,
        parsed_record=_parsed_record(body, order),
    )
    try:
        with db.begin_nested():
            db.add(review)
            db.flush()
    except IntegrityError:
        existing = db.scalar(
            select(PurchaseRefundReview)
            .where(
                PurchaseRefundReview.channel == body.channel,
                PurchaseRefundReview.external_refund_id == body.external_refund_id,
            )
            .with_for_update()
        )
        if existing is None:
            raise
        if not _same_request(existing, body):
            raise ApiError(
                409,
                "refund_external_conflict",
                "渠道退款编号已经用于另一笔退款记录。",
            )
        return existing
    audit(
        db,
        order.tenant_id,
        actor_id,
        "operator",
        "refund.review.opened",
        review.id,
        request_id,
        reason=body.reason,
    )
    return review


def list_reviews(
    db: Session,
    actor_id: UUID,
    status: RefundStatus | None,
    order_id: UUID | None,
    cursor: UUID | None,
    limit: int,
) -> RefundReviewPage:
    require_operator(db, actor_id)
    statement = select(PurchaseRefundReview)
    if status is not None:
        statement = statement.where(PurchaseRefundReview.status == status)
    if order_id is not None:
        statement = statement.where(PurchaseRefundReview.order_id == order_id)
    if cursor is not None:
        marker = db.get(PurchaseRefundReview, cursor)
        if marker is None:
            return RefundReviewPage(items=[], next_cursor=None)
        statement = statement.where(
            tuple_(PurchaseRefundReview.created_at, PurchaseRefundReview.id)
            < (marker.created_at, marker.id)
        )
    rows = list(
        db.scalars(
            statement.order_by(
                PurchaseRefundReview.created_at.desc(), PurchaseRefundReview.id.desc()
            ).limit(limit + 1)
        )
    )
    return RefundReviewPage(
        items=[
            RefundReviewView.model_validate(row, from_attributes=True)
            for row in rows[:limit]
        ],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


def get_review(db: Session, actor_id: UUID, review_id: UUID) -> PurchaseRefundReview:
    require_operator(db, actor_id)
    review = db.scalar(_review_query(review_id))
    if review is None:
        raise ApiError(404, "refund_review_not_found", "找不到退款核对记录。")
    return review


def _grant_entries(
    db: Session, order: PurchaseOrder
) -> tuple[list[CreditLedgerEntry], str | None]:
    item = ProductView.model_validate(order.snapshot)
    if item.kind != "credit_pack":
        return [], "membership_refund_requires_review"
    expected = []
    if item.credit_units:
        expected.append("purchase_package")
    if item.gift_units:
        expected.append("purchase_gift")
    entries = list(
        db.scalars(
            select(CreditLedgerEntry)
            .where(
                CreditLedgerEntry.account_id == order.account_id,
                CreditLedgerEntry.source_key == str(order.id),
                CreditLedgerEntry.source_type.in_(expected),
                CreditLedgerEntry.entry_type == "grant",
            )
            .order_by(CreditLedgerEntry.source_type)
            .with_for_update()
        )
    )
    if len(entries) != len(expected) or {entry.source_type for entry in entries} != set(
        expected
    ):
        event = db.get(FulfillmentEvent, order.id, with_for_update=True)
        if event is not None and event.status == "pending" and not entries:
            return [], None
        return [], "refund_fulfillment_inconsistent"
    if any(
        db.scalar(
            select(CreditLedgerEntry.id).where(
                CreditLedgerEntry.reverses_entry_id == entry.id
            )
        )
        is not None
        for entry in entries
    ):
        return [], "refund_fulfillment_inconsistent"
    return entries, None


def _mark_unfulfilled_refunded(
    db: Session, order: PurchaseOrder, now: datetime
) -> None:
    event = db.get(FulfillmentEvent, order.id, with_for_update=True)
    if event is not None and event.status == "pending":
        event.status = "review"
        event.last_error = "refunded_before_fulfillment"
        event.attempts += 1
        event.updated_at = now


def resolve_review(
    db: Session,
    actor_id: UUID,
    review_id: UUID,
    body: RefundResolutionRequest,
    request_id: str,
) -> ResolutionResult:
    require_operator(db, actor_id)
    review = db.scalar(_review_query(review_id, lock=True))
    if review is None:
        raise ApiError(404, "refund_review_not_found", "找不到退款核对记录。")
    if review.status != "review":
        if (review.status == "credits_reversed" and body.action == "confirm") or (
            review.status == "rejected" and body.action == "reject"
        ):
            return ResolutionResult(review)
        raise ApiError(
            409,
            "refund_review_already_resolved",
            "退款核对记录已经完成，不能重复处理。",
        )

    now = _now()
    review.attempts += 1
    review.updated_at = now
    review.resolved_by = actor_id
    review.resolved_request_id = request_id
    if body.action == "reject":
        review.status = "rejected"
        review.resolution_reason = body.reason
        review.resolved_at = now
        review.last_error = None
        audit(
            db,
            None,
            actor_id,
            "operator",
            "refund.review.rejected",
            review.id,
            request_id,
            reason=body.reason,
        )
        return ResolutionResult(review)

    order = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == review.order_id)
        .with_for_update()
    )
    if order is None or order.payment_status != "paid":
        error = ApiError(409, "refund_order_not_paid", "订单支付状态不允许冲正。")
        review.last_error = error.code
        return ResolutionResult(review, error)
    if review.currency != order.currency or review.refund_amount != order.amount:
        error = ApiError(
            409,
            "partial_refund_requires_review",
            "部分退款只能保留人工核对状态，系统不会自动撤销积分。",
        )
        review.last_error = error.code
        return ResolutionResult(review, error)

    entries, policy_error = _grant_entries(db, order)
    if policy_error == "membership_refund_requires_review":
        error = ApiError(
            409,
            policy_error,
            "会员退款需要人工核对，系统不会自动撤销会员或周期赠分。",
        )
        review.last_error = error.code
        return ResolutionResult(review, error)
    if policy_error is not None:
        error = ApiError(
            409,
            policy_error,
            "发放数据无法确认完整，系统不会自动撤销积分。",
        )
        review.last_error = error.code
        return ResolutionResult(review, error)

    try:
        # A nested transaction ensures a failed second reversal rolls back the
        # first one while the outer transaction still records this attempt.
        with db.begin_nested():
            for entry in entries:
                reverse_grant(
                    db,
                    order.account_id,
                    entry.id,
                    idempotency_key=f"refund:{review.id}:{entry.id}",
                    actor_id=actor_id,
                    request_id=request_id,
                )
    except ApiError as exc:
        review.last_error = exc.code
        return ResolutionResult(
            review, ApiError(409, exc.code, "积分批次已经消费、预占或无法完整冲正。")
        )

    if not entries:
        _mark_unfulfilled_refunded(db, order, now)
    review.status = "credits_reversed"
    review.last_error = None
    review.resolution_reason = body.reason
    review.resolved_at = now
    audit(
        db,
        order.tenant_id,
        actor_id,
        "operator",
        "refund.review.reversed",
        review.id,
        request_id,
        reason=body.reason,
    )
    return ResolutionResult(review)


def refund_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/ops/refunds", tags=["operator-refunds"])

    def account_for(
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(access_token(authorization))

    Identity = Annotated[Account, Depends(account_for)]

    @router.post("", response_model=RefundReviewView, status_code=201)
    def create(
        body: RefundReviewRequest, actor: Identity, request: Request
    ) -> RefundReviewView:
        with auth.sessions.begin() as db:
            review = open_review(db, actor.id, body, request.state.request_id)
            return RefundReviewView.model_validate(review, from_attributes=True)

    @router.get("", response_model=RefundReviewPage)
    def index(
        actor: Identity,
        status: RefundStatus | None = None,
        order_id: UUID | None = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> RefundReviewPage:
        with auth.sessions() as db:
            return list_reviews(db, actor.id, status, order_id, cursor, limit)

    @router.get("/{review_id}", response_model=RefundReviewView)
    def detail(review_id: UUID, actor: Identity) -> RefundReviewView:
        with auth.sessions() as db:
            return RefundReviewView.model_validate(
                get_review(db, actor.id, review_id), from_attributes=True
            )

    @router.post("/{review_id}/resolve", response_model=RefundReviewView)
    def resolve(
        review_id: UUID,
        body: RefundResolutionRequest,
        actor: Identity,
        request: Request,
    ) -> RefundReviewView:
        with auth.sessions.begin() as db:
            result = resolve_review(
                db, actor.id, review_id, body, request.state.request_id
            )
            view = RefundReviewView.model_validate(result.review, from_attributes=True)
        if result.error is not None:
            raise result.error
        return view

    return router
