"""Auditable manual review cases for external purchase refunds."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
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
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class PurchaseRefundReview(Base):
    __tablename__ = "purchase_refund_reviews"
    __table_args__ = (
        CheckConstraint(
            "status IN ('review','credits_reversed','rejected')",
            name="ck_purchase_refund_review_status",
        ),
        CheckConstraint(
            "refund_amount > 0 AND currency ~ '^[A-Z]{3}$'",
            name="ck_purchase_refund_review_amount",
        ),
        UniqueConstraint(
            "channel", "external_refund_id", name="uq_purchase_refund_external_id"
        ),
        Index(
            "uq_purchase_refund_reversed_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'credits_reversed'"),
        ),
        Index("ix_purchase_refund_review_queue", "status", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("purchase_orders.id"))
    channel: Mapped[str] = mapped_column(String(48))
    external_refund_id: Mapped[str] = mapped_column(String(160))
    refund_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    currency: Mapped[str] = mapped_column(String(3))
    reason: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(24), server_default="review")
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(64))
    opened_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    resolved_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    request_id: Mapped[str] = mapped_column(String(32))
    resolved_request_id: Mapped[str | None] = mapped_column(String(32))
    resolution_reason: Mapped[str | None] = mapped_column(String(300))
    parsed_record: Mapped[dict] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb"), default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
