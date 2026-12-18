"""Platform-owned model catalog and append-only point schedules."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, func, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from .errors import ApiError
from .models import Base
from .providers import Configuration, update_connection
from .organizations.management import audit, get_tenant, require_member, require_operator
from .organizations.models import Membership, Tenant

BEIJING = timezone(timedelta(hours=8))


class PlatformModel(Base):
    __tablename__ = "platform_models"
    __table_args__ = (
        CheckConstraint("NOT is_default OR active", name="ck_default_active"),
        Index("uq_platform_default", "is_default", unique=True, postgresql_where=text("is_default")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(100), unique=True)
    label: Mapped[str] = mapped_column(String(100))
    active: Mapped[bool] = mapped_column(default=False)
    is_default: Mapped[bool] = mapped_column(default=False)
    revision: Mapped[int] = mapped_column(default=1)
    provider: Mapped[str] = mapped_column(String(80))
    upstream_model: Mapped[str] = mapped_column(String(200))
    base_url: Mapped[str | None] = mapped_column(String(512))
    key_ciphertext: Mapped[bytes | None]
    timeout: Mapped[int]
    parameters: Mapped[dict] = mapped_column(JSONB)


class ModelRate(Base):
    __tablename__ = "model_rates"
    __table_args__ = (
        UniqueConstraint("model_id", "revision"),
        Index("ix_model_rate_effective", "model_id", "effective_at", "revision"),
        CheckConstraint("input_points >= 0 AND output_points >= 0", name="ck_model_rate_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    model_id: Mapped[UUID] = mapped_column(ForeignKey("platform_models.id"))
    revision: Mapped[int]
    input_points: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    output_points: Mapped[Decimal] = mapped_column(Numeric(14, 4))
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Price = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=4)]


class NewModel(Configuration):
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")]


class EditModel(Configuration):
    revision: int


class ModelChange(BaseModel):
    revision: int
    action: Literal["enable", "disable", "default"]


class Rename(BaseModel):
    revision: int
    label: Label


class Rate(BaseModel):
    revision: int
    input_points: Price
    output_points: Price
    effective_at: datetime | None = None

    @field_validator("effective_at", mode="before")
    @classmethod
    def parse_activation(cls, value):
        if value in ("", None):
            return None
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(BEIJING)
        if not isinstance(value, str):
            raise ValueError("Invalid activation time")
        return datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=BEIJING)

    def activation_label(self, db: Session) -> str:
        if self.effective_at is None:
            return "保存后立即生效"
        if self.effective_at <= db.scalar(select(func.now())):
            raise ApiError(422, "invalid_activation", "生效时间已过，请选择未来的北京时间或留空立即生效。")
        return f"{self.effective_at:%Y-%m-%d %H:%M}（北京时间）生效"


def choices(db: Session, tenant: Tenant | None = None, member: Membership | None = None) -> list[PlatformModel]:
    query = select(PlatformModel).where(PlatformModel.active)
    for scope in (tenant, member):
        if scope is not None and scope.model_codes is not None:
            query = query.where(PlatformModel.code.in_(scope.model_codes))
    return list(db.scalars(query.order_by(PlatformModel.is_default.desc(), PlatformModel.code)))


def available_models(db: Session, actor: UUID, tenant_id: UUID | None) -> list[PlatformModel]:
    if tenant_id is None:
        return choices(db)
    tenant = get_tenant(db, tenant_id, lock=False)
    return choices(db, tenant, require_member(db, tenant, actor, "model.invoke"))


def require_model(available: list[PlatformModel], code: str) -> PlatformModel:
    for item in available:
        if item.code == code:
            return item
    raise ApiError(422, "model_denied", "此模型已下架或超出可用范围，请重新选择。")


class Policy(BaseModel):
    revision: int
    mode: Literal["inherit", "custom"]
    codes: list[str] = Field(max_length=200)


def set_policy(db: Session, actor: UUID, tenant_id: UUID, member_id: UUID | None, body: Policy, request_id: str):
    tenant = get_tenant(db, tenant_id, lock=True)
    admin = require_member(db, tenant, actor, "tenant.models.manage")
    scope = tenant
    if member_id:
        scope = db.get(Membership, member_id)
        if not scope or scope.tenant_id != tenant_id or scope.status != "active":
            raise ApiError(404, "membership_not_found", "找不到该企业的有效成员。")
    if scope.model_revision != body.revision:
        raise ApiError(409, "policy_changed", "权限已变更，请刷新后重新设置。")
    codes = None
    if body.mode == "custom":
        allowed = {m.code for m in choices(db, tenant if member_id else None)}
        if not set(body.codes) <= allowed:
            raise ApiError(422, "model_denied", "只能分配上级范围内已上架的模型。")
        codes = sorted(set(body.codes))
    if scope.model_codes != codes:
        scope.model_codes = codes
        scope.model_revision += 1
        audit(db, tenant_id, actor, admin.role, "membership.models" if member_id else "tenant.models",
              scope.id, request_id, reason=f"v{scope.model_revision} · {body.mode} · {len(codes or [])}")


def manage(db: Session, actor: UUID, request_id: str, model_id: UUID | None, body: NewModel | EditModel | ModelChange | Rename | Rate):
    require_operator(db, actor)
    schedule = ""
    # Serialize rare administrative writes, including a concurrent change of default.
    db.execute(text("LOCK TABLE platform_models IN SHARE ROW EXCLUSIVE MODE"))
    if isinstance(body, NewModel):
        if db.scalar(select(PlatformModel.id).where(PlatformModel.code == body.code)):
            raise ApiError(409, "duplicate_model", "模型标识已存在，请在原记录中修改或重新上架。")
        model = PlatformModel(code=body.code)
        if not body.api_key.get_secret_value():
            raise ApiError(422, "key_required", "新增模型请填写 API 密钥。")
        update_connection(model, body)
        db.add(model)
        db.flush()
        action = "created"
    else:
        model = db.get(PlatformModel, model_id)
        if model is None:
            raise ApiError(404, "model_not_found", "未找到此模型。")
        if model.revision != body.revision:
            raise ApiError(409, "model_changed", "模型已变更，请刷新后重试。")
        model.revision += 1
        if isinstance(body, EditModel):
            update_connection(model, body)
            action = "configured"
        elif isinstance(body, Rate):
            schedule = " · " + body.activation_label(db)
            db.add(ModelRate(model_id=model.id, revision=model.revision,
                             effective_at=body.effective_at,
                             input_points=body.input_points, output_points=body.output_points))
            action = "rate_saved"
        elif isinstance(body, Rename):
            model.label = body.label
            action = "renamed"
        elif body.action == "default":
            if not model.active:
                raise ApiError(409, "model_inactive", "请先上架模型。")
            previous = db.scalars(select(PlatformModel).where(PlatformModel.is_default)).one()
            if previous.id == model.id:
                raise ApiError(409, "already_default", "此模型已是默认模型。")
            previous.is_default = False
            previous.revision += 1
            db.flush()
            model.is_default = True
            action = "default"
        else:
            if model.is_default and body.action == "disable":
                raise ApiError(409, "default_required", "请先将其他已上架模型设为默认，再下架此模型。")
            model.active = body.action == "enable"
            action = body.action
    audit(db, None, actor, "operator", f"model.{action}", model.id, request_id,
          reason=f"{model.code} · v{model.revision}{schedule}")
