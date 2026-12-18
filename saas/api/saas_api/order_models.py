"""Order snapshots, test-channel receipts and the fulfillment outbox."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .models import Base


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("buyer_id", "request_key", name="uq_order_buyer_request"),
        UniqueConstraint("payment_id", name="uq_order_payment"),
        CheckConstraint(
            "amount > 0 AND currency ~ '^[A-Z]{3}$'", name="ck_order_price"
        ),
        CheckConstraint(
            "payment_status IN ('pending','paid','cancelled')", name="ck_order_payment"
        ),
        Index("ix_order_history", "account_id", "buyer_id", "created_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    request_key: Mapped[UUID] = mapped_column(Uuid)
    buyer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("credit_accounts.id"))
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    beneficiary: Mapped[str] = mapped_column(String(320))
    product_id: Mapped[UUID] = mapped_column(ForeignKey("platform_products.id"))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    payment_id: Mapped[UUID] = mapped_column(Uuid, default=uuid4)
    payment_status: Mapped[str] = mapped_column(String(16), server_default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfillment: Mapped["FulfillmentEvent | None"] = relationship(lazy="selectin")

    @property
    def fulfillment_status(self) -> str:
        return self.fulfillment.status if self.fulfillment else "none"


class PaymentReceipt(Base):
    __tablename__ = "payment_receipts"
    __table_args__ = (
        CheckConstraint("result IN ('paid','cancelled')", name="ck_payment_result"),
        Index("ix_payment_receipts_order", "order_id"),
    )
    event_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[str | None] = mapped_column(String(32))
    order_id: Mapped[UUID] = mapped_column(ForeignKey("purchase_orders.id"))
    result: Mapped[str] = mapped_column(String(16))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PaymentReplay(Base):
    __tablename__ = "payment_receipt_replays"
    __table_args__ = (CheckConstraint("repeats > 0", name="ck_payment_replays_positive"),)

    event_id: Mapped[UUID] = mapped_column(ForeignKey("payment_receipts.event_id"), primary_key=True)
    repeats: Mapped[int] = mapped_column(BigInteger)
    request_id: Mapped[str] = mapped_column(String(32))
    last_received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PaymentCallbackFailure(Base):
    __tablename__ = "payment_callback_failures"
    __table_args__ = (
        CheckConstraint(
            "result IN ('paid','cancelled')",
            name="ck_payment_callback_failure_result",
        ),
        CheckConstraint(
            "amount > 0 AND currency ~ '^[A-Z]{3}$'",
            name="ck_payment_callback_failure_amount",
        ),
        CheckConstraint(
            "outcome_code IN ('payment_not_found','payment_mismatch','event_conflict')",
            name="ck_payment_callback_failure_outcome",
        ),
        Index("ix_payment_callback_failures_time", "received_at", "id"),
        Index("ix_payment_callback_failures_order", "order_id", "received_at"),
        Index("ix_payment_callback_failures_event", "event_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    event_id: Mapped[UUID] = mapped_column(Uuid)
    order_id: Mapped[UUID] = mapped_column(Uuid)
    payment_id: Mapped[UUID] = mapped_column(Uuid)
    result: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3))
    outcome_code: Mapped[str] = mapped_column(String(48))
    request_id: Mapped[str] = mapped_column(String(32))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FulfillmentEvent(Base):
    __tablename__ = "fulfillment_events"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','issued','review')", name="ck_fulfillment_status"
        ),
        Index("ix_fulfillment_queue", "status", "created_at"),
    )
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("purchase_orders.id"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
