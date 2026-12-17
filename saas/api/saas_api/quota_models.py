"""Enterprise quota policies and durable request reservations."""

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class CreditQuotaPolicy(Base):
    __tablename__ = "credit_quota_policies"
    __table_args__ = (
        CheckConstraint(
            "(scope_type = 'enterprise' AND department_id IS NULL AND membership_id IS NULL) OR "
            "(scope_type = 'department' AND department_id IS NOT NULL AND membership_id IS NULL) OR "
            "(scope_type = 'employee' AND department_id IS NULL AND membership_id IS NOT NULL)",
            name="ck_credit_quota_policy_scope",
        ),
        CheckConstraint("monthly_limit_units IS NULL OR monthly_limit_units >= 0", name="ck_credit_quota_limit"),
        CheckConstraint("revision > 0", name="ck_credit_quota_revision"),
        ForeignKeyConstraint(
            ("tenant_id", "department_id"),
            ("departments.tenant_id", "departments.id"),
            name="fk_credit_quota_department",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "membership_id"),
            ("memberships.tenant_id", "memberships.id"),
            name="fk_credit_quota_membership",
        ),
        UniqueConstraint(
            "tenant_id", "scope_type", "department_id", "membership_id",
            name="uq_credit_quota_scope", postgresql_nulls_not_distinct=True,
        ),
        Index("ix_credit_quota_policies_tenant", "tenant_id", "scope_type", "department_id", "membership_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    scope_type: Mapped[str] = mapped_column(String(16))
    department_id: Mapped[UUID | None] = mapped_column(Uuid)
    membership_id: Mapped[UUID | None] = mapped_column(Uuid)
    monthly_limit_units: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(server_default="1")
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CreditQuotaUsage(Base):
    __tablename__ = "credit_quota_usage"
    __table_args__ = (
        UniqueConstraint("policy_id", "cycle_start", name="uq_credit_quota_usage_cycle"),
        CheckConstraint("cycle_end > cycle_start", name="ck_credit_quota_cycle"),
        CheckConstraint("used_units >= 0 AND reserved_units >= 0", name="ck_credit_quota_usage_units"),
        Index("ix_credit_quota_usage_cycle", "cycle_start", "cycle_end"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    policy_id: Mapped[UUID] = mapped_column(ForeignKey("credit_quota_policies.id", ondelete="CASCADE"))
    cycle_start: Mapped[date] = mapped_column(Date)
    cycle_end: Mapped[date] = mapped_column(Date)
    used_units: Mapped[int] = mapped_column(BigInteger, server_default="0")
    reserved_units: Mapped[int] = mapped_column(BigInteger, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CreditReservation(Base):
    __tablename__ = "credit_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ("tenant_id", "membership_id"), ("memberships.tenant_id", "memberships.id"), name="fk_credit_reservation_membership"
        ),
        ForeignKeyConstraint(
            ("tenant_id", "department_id"),
            ("departments.tenant_id", "departments.id"),
            name="fk_credit_reservation_department",
        ),
        CheckConstraint("reserved_units > 0", name="ck_credit_reservation_reserved"),
        CheckConstraint(
            "((tenant_id IS NOT NULL AND membership_id IS NOT NULL AND personal_workspace_id IS NULL) OR "
            "(tenant_id IS NULL AND membership_id IS NULL AND personal_workspace_id IS NOT NULL))",
            name="ck_credit_reservation_owner",
        ),
        CheckConstraint("settled_units IS NULL OR settled_units >= 0", name="ck_credit_reservation_settled"),
        CheckConstraint("cycle_end > cycle_start", name="ck_credit_reservation_cycle"),
        CheckConstraint(
            "status IN ('reserved', 'unknown', 'settled', 'released')", name="ck_credit_reservation_status"
        ),
        UniqueConstraint("account_id", "idempotency_key", name="uq_credit_reservation_request"),
        UniqueConstraint("account_id", "id", name="uq_credit_reservation_account_id"),
        Index("ix_credit_reservations_tenant_status", "tenant_id", "status", "cycle_start"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("credit_accounts.id"))
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    membership_id: Mapped[UUID | None] = mapped_column(Uuid)
    personal_workspace_id: Mapped[UUID | None] = mapped_column(ForeignKey("personal_workspaces.id"))
    department_id: Mapped[UUID | None] = mapped_column(Uuid)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    cycle_start: Mapped[date] = mapped_column(Date)
    cycle_end: Mapped[date] = mapped_column(Date)
    reserved_units: Mapped[int] = mapped_column(BigInteger)
    settled_units: Mapped[int | None] = mapped_column(BigInteger)
    tenant_usage_id: Mapped[UUID | None] = mapped_column(ForeignKey("credit_quota_usage.id"))
    department_usage_id: Mapped[UUID | None] = mapped_column(ForeignKey("credit_quota_usage.id"))
    employee_usage_id: Mapped[UUID | None] = mapped_column(ForeignKey("credit_quota_usage.id"))
    status: Mapped[str] = mapped_column(String(16), server_default="reserved")
    request_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CreditReservationLot(Base):
    __tablename__ = "credit_reservation_lots"
    __table_args__ = (
        ForeignKeyConstraint(
            ("account_id", "lot_id"),
            ("credit_lots.account_id", "credit_lots.id"),
            name="fk_reservation_lot_owner",
        ),
        ForeignKeyConstraint(
            ("account_id", "reservation_id"),
            ("credit_reservations.account_id", "credit_reservations.id"),
            name="fk_reservation_lot_reservation_owner", ondelete="CASCADE",
        ),
        UniqueConstraint("reservation_id", "lot_id", name="uq_credit_reservation_lot"),
        CheckConstraint("reserved_units > 0", name="ck_credit_reservation_lot_reserved"),
        CheckConstraint("settled_units >= 0 AND settled_units <= reserved_units", name="ck_credit_reservation_lot_settled"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    reservation_id: Mapped[UUID] = mapped_column(Uuid)
    account_id: Mapped[UUID] = mapped_column(Uuid)
    lot_id: Mapped[UUID] = mapped_column(Uuid)
    reserved_units: Mapped[int] = mapped_column(BigInteger)
    settled_units: Mapped[int] = mapped_column(BigInteger, server_default="0")


class CreditSpendAllocation(Base):
    __tablename__ = "credit_spend_allocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ("account_id", "entry_id"),
            ("credit_ledger_entries.account_id", "credit_ledger_entries.id"),
            name="fk_credit_spend_entry_owner",
        ),
        ForeignKeyConstraint(
            ("account_id", "lot_id"),
            ("credit_lots.account_id", "credit_lots.id"),
            name="fk_credit_spend_lot_owner",
        ),
        UniqueConstraint("entry_id", "lot_id", name="uq_credit_spend_allocation_lot"),
        CheckConstraint("amount_units > 0", name="ck_credit_spend_allocation_amount"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(Uuid)
    entry_id: Mapped[UUID] = mapped_column(Uuid)
    lot_id: Mapped[UUID] = mapped_column(Uuid)
    amount_units: Mapped[int] = mapped_column(BigInteger)
