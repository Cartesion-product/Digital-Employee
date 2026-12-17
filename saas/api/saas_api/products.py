"""Versioned products and operator-only catalog mutations."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .credits import points_to_units
from .errors import ApiError
from .organizations.management import audit, require_operator
from .product_models import PlatformProduct

SKU_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")


class ProductChange(BaseModel):
    sku: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)
    ]
    kind: Literal["monthly_membership", "credit_pack"]
    audience: Literal["personal", "enterprise", "both"]
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
    ]
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=1000)
    ]
    currency: Annotated[
        str, StringConstraints(pattern=r"^[A-Z]{3}$", min_length=3, max_length=3)
    ]
    price_amount: Decimal = Field(gt=0, max_digits=14, decimal_places=4)
    credit_points: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    gift_points: Decimal = Field(ge=0, max_digits=14, decimal_places=4)
    duration_days: int = Field(ge=1, le=3650)
    # New products begin at revision 1. Existing records must submit the
    # revision shown by the page so concurrent edits are rejected.
    revision: int | None = Field(default=None, ge=1)

    @field_validator("sku")
    @classmethod
    def valid_sku(cls, value: str) -> str:
        if not SKU_PATTERN.fullmatch(value):
            raise ValueError(
                "Use lowercase letters, numbers, dots, dashes or underscores"
            )
        return value

    @model_validator(mode="after")
    def matches_product_kind(self):
        if self.kind == "monthly_membership" and (
            self.credit_points != 0 or self.gift_points <= 0
        ):
            raise ValueError(
                "Monthly memberships use monthly gift points and no package points"
            )
        if self.kind == "credit_pack" and self.credit_points <= 0:
            raise ValueError("Credit packages must include a positive point amount")
        if any(
            v.as_tuple().exponent < -4 for v in (self.credit_points, self.gift_points)
        ):
            raise ValueError("Points support at most four decimal places")
        return self

    def values(self) -> dict:
        return {
            "sku": self.sku,
            "kind": self.kind,
            "audience": self.audience,
            "name": self.name,
            "description": self.description,
            "currency": self.currency,
            "price_amount": self.price_amount,
            "credit_units": points_to_units(self.credit_points)
            if self.credit_points
            else 0,
            "gift_units": points_to_units(self.gift_points) if self.gift_points else 0,
            "duration_days": self.duration_days,
        }


def list_products(db: Session) -> list[PlatformProduct]:
    return list(
        db.scalars(
            select(PlatformProduct).order_by(
                PlatformProduct.sku, PlatformProduct.version.desc()
            )
        )
    )


def _product(db: Session, product_id: UUID) -> PlatformProduct:
    product = db.scalar(
        select(PlatformProduct)
        .where(PlatformProduct.id == product_id)
        .with_for_update()
    )
    if product is None:
        raise ApiError(404, "product_not_found", "找不到这个商品版本。")
    return product


def _check_revision(product: PlatformProduct, revision: int) -> None:
    if product.revision != revision:
        raise ApiError(409, "product_changed", "商品已被其他操作更新，请刷新后重试。")


def _record(
    db: Session, actor_id: UUID, request_id: str, action: str, product_id: UUID
) -> None:
    audit(db, None, actor_id, "operator", action, product_id, request_id)


def _insert_draft(
    db: Session, actor_id: UUID, request_id: str, body: ProductChange, version: int
) -> PlatformProduct:
    # A second writer can win between reading the catalog and inserting a draft.
    product = db.scalar(
        insert(PlatformProduct)
        .values(
            **body.values(),
            version=version,
            revision=1,
            status="draft",
            created_by=actor_id,
        )
        .on_conflict_do_nothing()
        .returning(PlatformProduct)
    )
    if product is None:
        if version == 1:
            raise ApiError(409, "product_sku_exists", "这个 SKU 已存在。")
        raise ApiError(409, "product_draft_exists", "这个商品已有待发布草稿。")
    action = "product.created" if version == 1 else "product.revised"
    _record(db, actor_id, request_id, action, product.id)
    return product


def save_draft(
    db: Session,
    actor_id: UUID,
    request_id: str,
    product_id: UUID | None,
    body: ProductChange,
) -> PlatformProduct:
    require_operator(db, actor_id)
    if product_id is None:
        return _insert_draft(db, actor_id, request_id, body, 1)

    source = _product(db, product_id)
    if body.revision is None:
        raise ApiError(422, "invalid_product", "请刷新商品页面后再保存。")
    _check_revision(source, body.revision)
    if body.sku != source.sku:
        raise ApiError(
            422, "product_sku_immutable", "SKU 创建后保持不变，请为新商品使用新的 SKU。"
        )
    if source.status == "draft":
        for name, value in body.values().items():
            setattr(source, name, value)
        source.revision += 1
        source.updated_at = datetime.now(UTC)
        _record(db, actor_id, request_id, "product.draft_updated", source.id)
        return source
    version = (
        db.scalar(
            select(func.max(PlatformProduct.version)).where(
                PlatformProduct.sku == source.sku
            )
        )
        or 0
    )
    return _insert_draft(db, actor_id, request_id, body, version + 1)


def publish_product(
    db: Session, actor_id: UUID, request_id: str, product_id: UUID, revision: int
) -> PlatformProduct:
    require_operator(db, actor_id)
    product = _product(db, product_id)
    _check_revision(product, revision)
    if product.status != "draft":
        raise ApiError(409, "product_not_draft", "请先保存商品草稿，再发布新版本。")
    previous = db.scalars(
        select(PlatformProduct)
        .where(
            PlatformProduct.sku == product.sku, PlatformProduct.status == "published"
        )
        .with_for_update()
    ).all()
    for old in previous:
        old.status = "retired"
        old.revision += 1
        old.updated_at = datetime.now(UTC)
    db.flush()  # Release the previous published index entry first.
    product.status = "published"
    product.revision += 1
    product.updated_at = datetime.now(UTC)
    _record(db, actor_id, request_id, "product.published", product.id)
    return product


def disable_product(
    db: Session, actor_id: UUID, request_id: str, product_id: UUID, revision: int
) -> PlatformProduct:
    require_operator(db, actor_id)
    product = _product(db, product_id)
    _check_revision(product, revision)
    if product.status != "published":
        raise ApiError(409, "product_not_published", "只有已上架的商品可以下架。")
    product.status = "disabled"
    product.revision += 1
    product.updated_at = datetime.now(UTC)
    _record(db, actor_id, request_id, "product.disabled", product.id)
    return product
