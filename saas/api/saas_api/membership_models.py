"""Paid membership terms and uniquely numbered credit-gift periods."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .models import Base


class MembershipSubscription(Base):
    __tablename__ = "membership_subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','cancelled','expired')",
            name="ck_membership_subscription_status",
        ),
        CheckConstraint(
            "current_period >= 0 AND current_period_end > current_period_start",
            name="ck_membership_subscription_period",
        ),
        Index(
            "uq_membership_subscription_current_account",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('active','cancelled')"),
        ),
        Index("ix_membership_subscription_expiry", "status", "current_period_end"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("credit_accounts.id"))
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    buyer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    product_sku: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    current_period: Mapped[int] = mapped_column(Integer, server_default="0")
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    current_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    cycles: Mapped[list["MembershipCreditCycle"]] = relationship(
        back_populates="subscription",
        order_by="MembershipCreditCycle.period",
        lazy="selectin",
    )


class MembershipCreditCycle(Base):
    __tablename__ = "membership_credit_cycles"
    __table_args__ = (
        UniqueConstraint(
            "subscription_id", "period", name="uq_membership_cycle_period"
        ),
        UniqueConstraint("order_id", name="uq_membership_cycle_order"),
        UniqueConstraint("credit_entry_id", name="uq_membership_cycle_credit_entry"),
        CheckConstraint(
            "status IN ('scheduled','issued')", name="ck_membership_cycle_status"
        ),
        CheckConstraint(
            "period >= 1 AND gift_units > 0 AND period_end > period_start",
            name="ck_membership_cycle_terms",
        ),
        Index("ix_membership_cycles_due", "status", "period_start"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey("membership_subscriptions.id")
    )
    period: Mapped[int] = mapped_column(Integer)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("purchase_orders.id"))
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    gift_units: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), server_default="scheduled")
    credit_entry_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("credit_ledger_entries.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subscription: Mapped[MembershipSubscription] = relationship(back_populates="cycles")
