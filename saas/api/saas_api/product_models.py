"""Versioned platform products for memberships and credit packages."""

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class PlatformProduct(Base):
    __tablename__ = "platform_products"
    __table_args__ = (
        UniqueConstraint("sku", "version", name="uq_platform_products_sku_version"),
        CheckConstraint(
            "kind IN ('monthly_membership', 'credit_pack')",
            name="ck_platform_products_kind",
        ),
        CheckConstraint(
            "audience IN ('personal', 'enterprise', 'both')",
            name="ck_platform_products_audience",
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'disabled', 'retired')",
            name="ck_platform_products_status",
        ),
        CheckConstraint("price_amount > 0", name="ck_platform_products_price"),
        CheckConstraint(
            "currency ~ '^[A-Z]{3}$'", name="ck_platform_products_currency"
        ),
        CheckConstraint(
            "credit_units >= 0 AND gift_units >= 0", name="ck_platform_products_credits"
        ),
        CheckConstraint(
            "(kind = 'monthly_membership' AND credit_units = 0 AND gift_units > 0) OR "
            "(kind = 'credit_pack' AND credit_units > 0)",
            name="ck_platform_products_benefits",
        ),
        CheckConstraint(
            "duration_days BETWEEN 1 AND 3650", name="ck_platform_products_duration"
        ),
        CheckConstraint(
            "version >= 1 AND revision >= 1", name="ck_platform_products_version"
        ),
        Index(
            "uq_platform_products_active_version",
            "sku",
            "status",
            unique=True,
            postgresql_where=text("status IN ('draft', 'published')"),
        ),
        Index("ix_platform_products_status_sku", "status", "sku", "version"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    sku: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer, server_default="1")
    kind: Mapped[str] = mapped_column(String(24))
    audience: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), server_default="draft")
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(1000))
    currency: Mapped[str] = mapped_column(String(3))
    price_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4))
    credit_units: Mapped[int] = mapped_column(BigInteger, server_default="0")
    gift_units: Mapped[int] = mapped_column(BigInteger, server_default="0")
    duration_days: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
