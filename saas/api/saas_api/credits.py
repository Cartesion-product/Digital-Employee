"""Credit balances, idempotent grants, reversals and account-scoped queries."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .auth.routes import access_token, bearer
from .auth.schemas import Account
from .auth.service import AuthService
from .credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from .errors import ApiError
from .organizations.context import read_context
from .quota_models import CreditReservation, CreditReservationLot
from .task_models import TaskOwner

POINT_SCALE = 10_000
MAX_UNITS = 2**63 - 1


def points_to_units(points: Decimal) -> int:
    """Convert points with at most four fractional digits to exact integer units."""
    if not points.is_finite() or points <= 0 or points.as_tuple().exponent < -4:
        raise ValueError(
            "credits must be positive and have at most four decimal places"
        )
    scaled = points * POINT_SCALE
    if scaled != scaled.to_integral_value() or scaled > MAX_UNITS:
        raise ValueError("credits exceed the supported precision or range")
    return int(scaled)


def units_to_points(units: int) -> Decimal:
    return Decimal(units) / POINT_SCALE


class CreditBalance(BaseModel):
    account_id: UUID
    space: Literal["personal", "enterprise"]
    balance_units: int
    available_units: int
    reserved_units: int
    points_per_credit: int = POINT_SCALE


class CreditEntryView(BaseModel):
    id: UUID
    entry_type: Literal["grant", "reversal", "spend"]
    amount_units: int
    source_type: str
    source_key: str
    reverses_entry_id: UUID | None
    created_at: datetime


class CreditEntryPage(BaseModel):
    items: list[CreditEntryView]
    next_cursor: UUID | None


class ModelUsage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    reasoning_tokens: int | None = None


class ModelCallUsageView(BaseModel):
    id: UUID
    task_id: UUID
    model: str
    state: str
    billing_state: str
    charged_units: int | None
    usage: ModelUsage
    started_at: datetime
    duration_ms: int | None
    first_byte_ms: int | None
    error: str | None


class ModelCallUsagePage(BaseModel):
    items: list[ModelCallUsageView]
    next_cursor: UUID | None


def _resolve_account(
    db: Session, actor: Account, tenant_id: UUID | None
) -> tuple[CreditAccount, str]:
    if tenant_id is None:
        account_id, space = actor.personal_workspace_id, "personal"
        statement = select(CreditAccount).where(
            CreditAccount.personal_workspace_id == account_id
        )
    else:
        context = read_context(db, actor)
        membership = next(
            (item for item in context.memberships if item.tenant_id == tenant_id), None
        )
        if membership is None or "model.invoke" not in membership.permissions:
            raise ApiError(404, "tenant_not_found", "Enterprise not found")
        account_id, space = tenant_id, "enterprise"
        statement = select(CreditAccount).where(CreditAccount.tenant_id == account_id)
    credit_account = db.scalar(statement)
    if credit_account is None:
        raise ApiError(
            503, "credit_account_unavailable", "Credit account is not available"
        )
    return credit_account, space


def balance(
    db: Session, actor: Account, tenant_id: UUID | None = None
) -> CreditBalance:
    account, space = _resolve_account(db, actor, tenant_id)
    now = datetime.now(UTC)
    available = db.scalar(
        select(func.coalesce(func.sum(CreditLot.remaining_units), 0)).where(
            CreditLot.account_id == account.id,
            or_(CreditLot.expires_at.is_(None), CreditLot.expires_at > now),
        )
    )
    reserved = db.scalar(
        select(func.coalesce(func.sum(CreditReservationLot.reserved_units), 0))
        .join(CreditReservation, CreditReservation.id == CreditReservationLot.reservation_id)
        .join(CreditLot, CreditLot.id == CreditReservationLot.lot_id)
        .where(
            CreditReservation.account_id == account.id,
            CreditReservation.status.in_(("reserved", "unknown")),
            or_(CreditLot.expires_at.is_(None), CreditLot.expires_at > now),
        )
    )
    available = max(0, available - reserved)
    return CreditBalance(
        account_id=account.id,
        space=space,
        balance_units=account.balance_units,
        available_units=available,
        reserved_units=max(0, reserved),
    )


def entries(
    db: Session, actor: Account, tenant_id: UUID | None, cursor: UUID | None, limit: int
) -> CreditEntryPage:
    account, _ = _resolve_account(db, actor, tenant_id)
    query = select(CreditLedgerEntry).where(CreditLedgerEntry.account_id == account.id)
    if cursor:
        marker = db.scalar(
            select(CreditLedgerEntry).where(
                CreditLedgerEntry.id == cursor,
                CreditLedgerEntry.account_id == account.id,
            )
        )
        if marker is None:
            return CreditEntryPage(items=[], next_cursor=None)
        query = query.where(
            (CreditLedgerEntry.created_at < marker.created_at)
            | (
                (CreditLedgerEntry.created_at == marker.created_at)
                & (CreditLedgerEntry.id < marker.id)
            )
        )
    rows = list(
        db.scalars(
            query.order_by(
                CreditLedgerEntry.created_at.desc(), CreditLedgerEntry.id.desc()
            ).limit(limit + 1)
        )
    )
    return CreditEntryPage(
        items=[
            CreditEntryView.model_validate(row, from_attributes=True)
            for row in rows[:limit]
        ],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


def model_call_usage(
    db: Session,
    actor: Account,
    tenant_id: UUID | None,
    cursor: UUID | None,
    limit: int,
) -> ModelCallUsagePage:
    """Return the signed-in user's own call summaries for one authorized payer space."""
    # Import at request time because the model-call recorder imports billing, which
    # imports this module's POINT_SCALE constant.
    from .model_calls import ModelCall

    _resolve_account(db, actor, tenant_id)
    query = (
        select(ModelCall)
        .join(TaskOwner, TaskOwner.id == ModelCall.task_id)
        .where(TaskOwner.user_id == actor.id)
    )
    if tenant_id is None:
        query = query.where(TaskOwner.personal_workspace_id == actor.personal_workspace_id)
    else:
        query = query.where(TaskOwner.tenant_id == tenant_id)
    if cursor:
        marker = db.scalar(
            query.where(ModelCall.id == cursor)
        )
        if marker is None:
            return ModelCallUsagePage(items=[], next_cursor=None)
        query = query.where(
            (ModelCall.started_at < marker.started_at)
            | ((ModelCall.started_at == marker.started_at) & (ModelCall.id < marker.id))
        )
    rows = list(
        db.scalars(query.order_by(ModelCall.started_at.desc(), ModelCall.id.desc()).limit(limit + 1))
    )
    items = []
    for row in rows[:limit]:
        raw = row.usage or {}
        counts = {}
        for field in ("prompt_tokens", "completion_tokens", "total_tokens", "cached_tokens", "reasoning_tokens"):
            value = raw.get(field)
            if type(value) is int and value >= 0:
                counts[field] = value
        items.append(ModelCallUsageView(
            id=row.id,
            task_id=row.task_id,
            model=row.code,
            state=row.state,
            billing_state=row.billing_state,
            charged_units=row.charged_units,
            usage=ModelUsage(**counts),
            started_at=row.started_at,
            duration_ms=row.duration_ms,
            first_byte_ms=row.first_byte_ms,
            error=row.error,
        ))
    return ModelCallUsagePage(items=items, next_cursor=rows[limit - 1].id if len(rows) > limit else None)


def grant_credits(
    db: Session,
    account_id: UUID,
    points: Decimal,
    *,
    source_type: str,
    source_key: str,
    idempotency_key: str,
    expires_at: datetime | None = None,
    actor_id: UUID | None = None,
    request_id: str | None = None,
) -> CreditLedgerEntry:
    """Grant credits for trusted payment or test code inside its caller's transaction."""
    units = points_to_units(points)
    account = db.scalar(
        select(CreditAccount).where(CreditAccount.id == account_id).with_for_update()
    )
    if account is None:
        raise ApiError(404, "credit_account_not_found", "Credit account not found")
    existing = db.scalar(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.account_id == account_id,
            or_(
                CreditLedgerEntry.idempotency_key == idempotency_key,
                (CreditLedgerEntry.source_type == source_type)
                & (CreditLedgerEntry.source_key == source_key),
            ),
        )
    )
    if existing:
        if (
            existing.entry_type != "grant"
            or existing.amount_units != units
            or existing.source_type != source_type
            or existing.source_key != source_key
            or existing.idempotency_key != idempotency_key
        ):
            raise ApiError(
                409,
                "credit_idempotency_conflict",
                "Credit grant key was already used with different details",
            )
        return existing
    lot = CreditLot(
        id=uuid4(),
        account_id=account_id,
        source_type=source_type,
        source_key=source_key,
        original_units=units,
        remaining_units=units,
        expires_at=expires_at,
    )
    db.add(lot)
    db.flush()
    entry = CreditLedgerEntry(
        id=uuid4(),
        account_id=account_id,
        lot_id=lot.id,
        entry_type="grant",
        amount_units=units,
        source_type=source_type,
        source_key=source_key,
        idempotency_key=idempotency_key,
        created_by=actor_id,
        request_id=request_id,
    )
    account.balance_units += units
    db.add(entry)
    db.flush()
    return entry


def reverse_grant(
    db: Session,
    account_id: UUID,
    entry_id: UUID,
    *,
    idempotency_key: str,
    actor_id: UUID | None = None,
    request_id: str | None = None,
) -> CreditLedgerEntry:
    """Append one full reversal, refusing to claw back already consumed lot units."""
    account = db.scalar(
        select(CreditAccount).where(CreditAccount.id == account_id).with_for_update()
    )
    if account is None:
        raise ApiError(404, "credit_account_not_found", "Credit account not found")
    original = db.scalar(
        select(CreditLedgerEntry)
        .where(
            CreditLedgerEntry.id == entry_id, CreditLedgerEntry.account_id == account_id
        )
        .with_for_update()
    )
    if original is None or original.entry_type != "grant":
        raise ApiError(404, "credit_grant_not_found", "Credit grant not found")
    prior = db.scalar(
        select(CreditLedgerEntry).where(CreditLedgerEntry.reverses_entry_id == entry_id)
    )
    if prior:
        if prior.idempotency_key != idempotency_key:
            raise ApiError(
                409, "credit_already_reversed", "Credit grant has already been reversed"
            )
        return prior
    lot = db.get(CreditLot, original.lot_id, with_for_update=True)
    outstanding_reservation = db.scalar(
        select(func.count())
        .select_from(CreditReservationLot)
        .join(CreditReservation, CreditReservation.id == CreditReservationLot.reservation_id)
        .where(
            CreditReservationLot.lot_id == original.lot_id,
            CreditReservation.status.in_(("reserved", "unknown")),
        )
    )
    if (
        lot is None
        or lot.remaining_units != original.amount_units
        or account.balance_units < original.amount_units
        or outstanding_reservation
    ):
        raise ApiError(
            409,
            "credit_already_consumed",
            "The granted credits are no longer fully available",
        )
    entry = CreditLedgerEntry(
        id=uuid4(),
        account_id=account_id,
        lot_id=lot.id,
        entry_type="reversal",
        amount_units=-original.amount_units,
        source_type="reversal",
        source_key=str(original.id),
        idempotency_key=idempotency_key,
        reverses_entry_id=original.id,
        created_by=actor_id,
        request_id=request_id,
    )
    lot.remaining_units = 0
    account.balance_units -= original.amount_units
    db.add(entry)
    db.flush()
    return entry


def credit_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/credits", tags=["credits"])

    def account_for(
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(access_token(authorization))

    Identity = Annotated[Account, Depends(account_for)]
    TenantId = Annotated[UUID | None, Query(alias="tenant_id")]

    @router.get("/balance", response_model=CreditBalance)
    def get_balance(actor: Identity, tenant_id: TenantId = None):
        with auth.sessions() as db:
            return balance(db, actor, tenant_id)

    @router.get("/entries", response_model=CreditEntryPage)
    def get_entries(
        actor: Identity,
        tenant_id: TenantId = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
    ):
        with auth.sessions() as db:
            return entries(db, actor, tenant_id, cursor, limit)

    @router.get("/calls", response_model=ModelCallUsagePage)
    def get_calls(
        actor: Identity,
        tenant_id: TenantId = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        with auth.sessions() as db:
            return model_call_usage(db, actor, tenant_id, cursor, limit)

    return router
