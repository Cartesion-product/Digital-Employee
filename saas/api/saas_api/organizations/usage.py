"""Tenant usage at the original task scope, without exposing call bodies."""

from datetime import UTC, date, datetime, time
from uuid import UUID

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from ..credits_models import CreditAccount, CreditLedgerEntry
from ..model_calls import ModelCall
from ..models import PasswordIdentity
from ..quota_models import CreditReservation
from ..task_models import TaskOwner
from .management import get_tenant, require_member
from .models import Department


class UsageFilters(BaseModel):
    start: date | None = None
    end: date | None = None
    department_id: UUID | None = None
    membership_id: UUID | None = None
    model: str | None = Field(default=None, max_length=100)
    task_id: UUID | None = None
    page: int = Field(default=1, ge=1, le=1_000_000)

    @model_validator(mode="after")
    def valid_dates(self):
        if self.start and self.end and self.start > self.end:
            raise ValueError("Invalid date range")
        return self


class UsageItem(BaseModel):
    id: UUID
    started_at: datetime
    task_id: UUID
    department_id: UUID
    department: str
    membership_id: UUID
    employee: str | None
    model: str
    billing_state: str
    reserved_units: int
    spent_units: int


class UsageTotals(BaseModel):
    calls: int
    reserved_units: int
    spent_units: int


class UsageGroup(UsageTotals):
    department: str
    department_id: UUID
    membership_id: UUID
    employee: str | None


class UsageReport(UsageTotals):
    tenant_name: str
    items: list[UsageItem]
    groups: list[UsageGroup]
    page: int
    pages: int


def _matching(tenant_id: UUID, filters: UsageFilters):
    # The ledger has one spend per reservation, even if it draws on several lots.
    query = (
        select(
            ModelCall.id,
            ModelCall.started_at,
            ModelCall.task_id,
            ModelCall.code.label("model"),
            ModelCall.billing_state,
            TaskOwner.department_id,
            Department.name.label("department"),
            TaskOwner.membership_id,
            PasswordIdentity.email.label("employee"),
            CreditReservation.id.label("reservation_id"),
            case(
                (CreditReservation.status.in_(("reserved", "unknown")), CreditReservation.reserved_units),
                else_=0,
            ).label("reserved_units"),
            func.coalesce(-CreditLedgerEntry.amount_units, 0).label("spent_units"),
        )
        .select_from(ModelCall)
        .join(TaskOwner, TaskOwner.id == ModelCall.task_id)
        .join(Department, Department.id == TaskOwner.department_id)
        .join(CreditAccount, CreditAccount.tenant_id == TaskOwner.tenant_id)
        .outerjoin(PasswordIdentity, PasswordIdentity.user_id == TaskOwner.user_id)
        .outerjoin(
            CreditReservation,
            and_(
                CreditReservation.id == ModelCall.reservation_id,
                CreditReservation.account_id == CreditAccount.id,
            ),
        )
        .outerjoin(
            CreditLedgerEntry,
            and_(
                CreditLedgerEntry.reservation_id == CreditReservation.id,
                CreditLedgerEntry.account_id == CreditAccount.id,
                CreditLedgerEntry.entry_type == "spend",
            ),
        )
        .where(TaskOwner.tenant_id == tenant_id, ModelCall.is_test.is_(False))
    )
    if filters.start:
        query = query.where(ModelCall.started_at >= datetime.combine(filters.start, time.min, UTC))
    if filters.end:
        query = query.where(ModelCall.started_at <= datetime.combine(filters.end, time.max, UTC))
    for column, value in (
        (TaskOwner.department_id, filters.department_id),
        (TaskOwner.membership_id, filters.membership_id),
        (ModelCall.code, filters.model),
        (ModelCall.task_id, filters.task_id),
    ):
        if value is not None:
            query = query.where(column == value)
    return query.subquery()


def usage_report(db: Session, tenant_id: UUID, actor_id: UUID, filters: UsageFilters) -> UsageReport:
    tenant = get_tenant(db, tenant_id, lock=False)
    require_member(db, tenant, actor_id, "tenant.audit.read")
    rows = _matching(tenant_id, filters)
    c = rows.c
    # Count a reservation once, including after a repeated call record.
    sequence = func.row_number().over(partition_by=c.reservation_id, order_by=(c.started_at, c.id))
    dedup = select(rows, sequence.label("seq")).subquery()
    d = dedup.c
    keys = (d.department_id, d.department, d.membership_id, d.employee)
    grouped = (
        select(
            *keys,
            func.count().label("calls"),
            func.sum(case((d.seq == 1, d.reserved_units), else_=0)).label("reserved_units"),
            func.sum(case((d.seq == 1, d.spent_units), else_=0)).label("spent_units"),
        )
        .group_by(*keys)
        .order_by(d.department, d.employee, d.membership_id)
    )
    groups = [UsageGroup.model_validate(row) for row in db.execute(grouped).mappings()]
    total = sum(group.calls for group in groups)
    size = 25
    detail = select(rows).order_by(c.started_at.desc(), c.id.desc()).limit(size).offset((filters.page - 1) * size)
    return UsageReport(
        tenant_name=tenant.name,
        calls=total,
        spent_units=sum(group.spent_units for group in groups),
        reserved_units=sum(group.reserved_units for group in groups),
        groups=groups,
        items=[UsageItem.model_validate(row) for row in db.execute(detail).mappings()],
        page=filters.page,
        pages=max(1, (total + size - 1) // size),
    )
