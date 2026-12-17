"""Credit accounts, expiring lots and an immutable accounting ledger."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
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


class CreditAccount(Base):
    __tablename__ = "credit_accounts"
    __table_args__ = (
        CheckConstraint(
            "(personal_workspace_id IS NOT NULL AND tenant_id IS NULL) OR "
            "(personal_workspace_id IS NULL AND tenant_id IS NOT NULL)",
            name="ck_credit_accounts_owner",
        ),
        CheckConstraint("balance_units >= 0", name="ck_credit_accounts_balance"),
        UniqueConstraint("personal_workspace_id", name="uq_credit_accounts_personal"),
        UniqueConstraint("tenant_id", name="uq_credit_accounts_tenant"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    personal_workspace_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("personal_workspaces.id")
    )
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    balance_units: Mapped[int] = mapped_column(BigInteger, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CreditLot(Base):
    __tablename__ = "credit_lots"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "source_type", "source_key", name="uq_credit_lot_source"
        ),
        UniqueConstraint("account_id", "id", name="uq_credit_lot_account_id"),
        CheckConstraint("original_units > 0", name="ck_credit_lots_original"),
        CheckConstraint(
            "remaining_units >= 0 AND remaining_units <= original_units",
            name="ck_credit_lots_remaining",
        ),
        Index("ix_credit_lots_expiry", "account_id", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("credit_accounts.id"))
    source_type: Mapped[str] = mapped_column(String(32))
    source_key: Mapped[str] = mapped_column(String(120))
    original_units: Mapped[int] = mapped_column(BigInteger)
    remaining_units: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CreditLedgerEntry(Base):
    __tablename__ = "credit_ledger_entries"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "idempotency_key", name="uq_credit_entry_idempotency"
        ),
        UniqueConstraint(
            "account_id", "source_type", "source_key", name="uq_credit_entry_source"
        ),
        UniqueConstraint("account_id", "id", name="uq_credit_entry_account_id"),
        UniqueConstraint("reverses_entry_id", name="uq_credit_entry_reversal"),
        UniqueConstraint("reservation_id", name="uq_credit_entry_reservation"),
        ForeignKeyConstraint(
            ("account_id", "lot_id"),
            ("credit_lots.account_id", "credit_lots.id"),
            name="fk_credit_entry_lot",
        ),
        ForeignKeyConstraint(
            ("account_id", "reservation_id"),
            ("credit_reservations.account_id", "credit_reservations.id"),
            name="fk_credit_entry_reservation",
        ),
        ForeignKeyConstraint(
            ("account_id", "reverses_entry_id"),
            ("credit_ledger_entries.account_id", "credit_ledger_entries.id"),
            name="fk_credit_entry_reversal_account",
        ),
        CheckConstraint(
            "(entry_type = 'grant' AND amount_units > 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NULL "
            "AND reservation_id IS NULL) OR "
            "(entry_type = 'reversal' AND amount_units < 0 AND lot_id IS NOT NULL AND reverses_entry_id IS NOT NULL "
            "AND reservation_id IS NULL) OR "
            "(entry_type = 'spend' AND amount_units < 0 AND lot_id IS NULL AND reverses_entry_id IS NULL "
            "AND reservation_id IS NOT NULL)",
            name="ck_credit_entry_shape",
        ),
        CheckConstraint("amount_units <> 0", name="ck_credit_entry_amount"),
        Index("ix_credit_entries_account_created", "account_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("credit_accounts.id"))
    lot_id: Mapped[UUID | None] = mapped_column(Uuid)
    entry_type: Mapped[str] = mapped_column(String(16))
    amount_units: Mapped[int] = mapped_column(BigInteger)
    source_type: Mapped[str] = mapped_column(String(32))
    source_key: Mapped[str] = mapped_column(String(120))
    idempotency_key: Mapped[str] = mapped_column(String(120))
    reservation_id: Mapped[UUID | None] = mapped_column(Uuid)
    reverses_entry_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("credit_ledger_entries.id")
    )
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id"))
    request_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
