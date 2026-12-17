"""Enterprise monthly limits and atomic credit reservation settlement."""

from datetime import UTC, date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .credits import MAX_UNITS
from .credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from .errors import ApiError
from .models import PasswordIdentity, PersonalWorkspace, User
from .organizations.context import tenant_permissions
from .organizations.management import audit, get_tenant, require_member
from .organizations.models import Department, MemberDepartment, Membership
from .quota_models import (
    CreditQuotaPolicy,
    CreditQuotaUsage,
    CreditReservation,
    CreditReservationLot,
    CreditSpendAllocation,
)

QuotaScope = Literal["enterprise", "department", "employee"]
QUOTA_LABELS = {"enterprise": "企业", "department": "部门", "employee": "员工"}
ACTIVE_RESERVATIONS = ("reserved", "unknown")


def monthly_cycle(now: datetime | None = None) -> tuple[date, date]:
    """Return the half-open UTC calendar month containing ``now``."""
    current = (now or datetime.now(UTC)).astimezone(UTC).date()
    start = current.replace(day=1)
    end = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    return start, end


class QuotaPolicyChange(BaseModel):
    scope_type: QuotaScope
    department_id: UUID | None = None
    membership_id: UUID | None = None
    monthly_limit_units: Annotated[int, Field(ge=0, le=MAX_UNITS)] | None = None
    expected_revision: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def validate_scope(self):
        valid = (
            self.scope_type == "enterprise" and self.department_id is None and self.membership_id is None
        ) or (
            self.scope_type == "department" and self.department_id is not None and self.membership_id is None
        ) or (
            self.scope_type == "employee" and self.department_id is None and self.membership_id is not None
        )
        if not valid:
            raise ValueError("scope identifiers must match the quota scope")
        return self


class QuotaScopeView(BaseModel):
    scope_type: QuotaScope
    scope_id: UUID | None
    name: str
    monthly_limit_units: int | None
    used_units: int
    reserved_units: int
    available_units: int | None
    revision: int


class QuotaDirectory(BaseModel):
    tenant_id: UUID
    tenant_name: str
    cycle_start: date
    cycle_end: date
    scopes: list[QuotaScopeView]


class QuotaUsage(BaseModel):
    tenant_id: UUID
    membership_id: UUID
    cycle_start: date
    cycle_end: date
    scopes: list[QuotaScopeView]


def _scope_filter(tenant_id: UUID, scope_type: str, scope_id: UUID | None):
    statement = select(CreditQuotaPolicy).where(
        CreditQuotaPolicy.tenant_id == tenant_id,
        CreditQuotaPolicy.scope_type == scope_type,
    )
    if scope_type == "enterprise":
        statement = statement.where(
            CreditQuotaPolicy.department_id.is_(None), CreditQuotaPolicy.membership_id.is_(None)
        )
    elif scope_type == "department":
        statement = statement.where(CreditQuotaPolicy.department_id == scope_id)
    else:
        statement = statement.where(CreditQuotaPolicy.membership_id == scope_id)
    return statement


def _usage_for_policy(
    db: Session, policy: CreditQuotaPolicy | None, cycle_start: date, cycle_end: date
) -> tuple[int, int]:
    if policy is None:
        return 0, 0
    usage = db.scalar(
        select(CreditQuotaUsage).where(
            CreditQuotaUsage.policy_id == policy.id,
            CreditQuotaUsage.cycle_start == cycle_start,
        )
    )
    if usage is None:
        return 0, 0
    return usage.used_units, usage.reserved_units


def _scope_view(
    db: Session,
    tenant_id: UUID,
    scope_type: QuotaScope,
    scope_id: UUID | None,
    name: str,
    cycle_start: date,
    cycle_end: date,
) -> QuotaScopeView:
    policy = db.scalar(_scope_filter(tenant_id, scope_type, scope_id))
    used, reserved = _usage_for_policy(db, policy, cycle_start, cycle_end)
    limit = policy.monthly_limit_units if policy else None
    available = None if limit is None else max(0, limit - used - reserved)
    return QuotaScopeView(
        scope_type=scope_type,
        scope_id=scope_id,
        name=name,
        monthly_limit_units=limit,
        used_units=used,
        reserved_units=reserved,
        available_units=available,
        revision=policy.revision if policy else 0,
    )


def quota_directory(db: Session, tenant_id: UUID, actor_id: UUID) -> QuotaDirectory:
    tenant = get_tenant(db, tenant_id, lock=False)
    require_member(db, tenant, actor_id, "tenant.departments.manage")
    start, end = monthly_cycle()
    scopes = [_scope_view(db, tenant_id, "enterprise", None, tenant.name, start, end)]
    departments = db.scalars(
        select(Department)
        .where(Department.tenant_id == tenant_id, Department.active.is_(True))
        .order_by(Department.name, Department.id)
    ).all()
    scopes.extend(
        _scope_view(db, tenant_id, "department", department.id, department.name, start, end)
        for department in departments
    )
    members = db.execute(
        select(Membership, PasswordIdentity.email, User.disabled_at)
        .join(User, User.id == Membership.user_id)
        .outerjoin(PasswordIdentity, PasswordIdentity.user_id == Membership.user_id)
        .where(Membership.tenant_id == tenant_id, Membership.status == "active")
        .order_by(PasswordIdentity.email, Membership.id)
    ).all()
    scopes.extend(
        _scope_view(
            db,
            tenant_id,
            "employee",
            member.id,
            (email or str(member.id)) + (" · 已停用账号" if disabled_at else ""),
            start,
            end,
        )
        for member, email, disabled_at in members
    )
    return QuotaDirectory(tenant_id=tenant_id, tenant_name=tenant.name, cycle_start=start, cycle_end=end, scopes=scopes)


def member_quota_usage(db: Session, tenant_id: UUID, actor_id: UUID) -> QuotaUsage:
    tenant = get_tenant(db, tenant_id, lock=False)
    member = require_member(db, tenant, actor_id)
    start, end = monthly_cycle()
    scopes = [_scope_view(db, tenant_id, "enterprise", None, tenant.name, start, end)]
    departments = db.scalars(
        select(Department)
        .join(
            MemberDepartment,
            (MemberDepartment.tenant_id == Department.tenant_id)
            & (MemberDepartment.department_id == Department.id),
        )
        .where(MemberDepartment.membership_id == member.id, Department.active)
        .order_by(Department.name, Department.id)
    ).all()
    scopes.extend(
        _scope_view(db, tenant_id, "department", department.id, department.name, start, end)
        for department in departments
    )
    scopes.append(_scope_view(db, tenant_id, "employee", member.id, "本人", start, end))
    return QuotaUsage(tenant_id=tenant_id, membership_id=member.id, cycle_start=start, cycle_end=end, scopes=scopes)


def set_quota_policy(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    body: QuotaPolicyChange,
    request_id: str,
) -> QuotaScopeView:
    tenant = get_tenant(db, tenant_id, lock=True)
    actor = require_member(db, tenant, actor_id, "tenant.departments.manage")
    scope_id = body.department_id or body.membership_id
    if body.scope_type == "department":
        department = db.get(Department, body.department_id)
        if department is None or department.tenant_id != tenant_id or not department.active:
            raise ApiError(404, "department_not_found", "Active enterprise department not found")
        name = department.name
    elif body.scope_type == "employee":
        member = db.get(Membership, body.membership_id)
        if member is None or member.tenant_id != tenant_id or member.status != "active":
            raise ApiError(404, "membership_not_found", "Active enterprise member not found")
        identity = db.get(PasswordIdentity, member.user_id)
        name = identity.email if identity else str(member.id)
    else:
        name = tenant.name

    statement = _scope_filter(tenant_id, body.scope_type, scope_id).with_for_update()
    policy = db.scalar(statement)
    actual_revision = policy.revision if policy else 0
    if actual_revision != body.expected_revision:
        raise ApiError(409, "quota_policy_changed", "The quota changed. Refresh before saving again")
    if policy is None:
        policy = CreditQuotaPolicy(
            id=uuid4(),
            tenant_id=tenant_id,
            scope_type=body.scope_type,
            department_id=body.department_id,
            membership_id=body.membership_id,
            monthly_limit_units=body.monthly_limit_units,
            revision=1,
            updated_by=actor_id,
        )
        db.add(policy)
    else:
        policy.monthly_limit_units = body.monthly_limit_units
        policy.revision += 1
        policy.updated_by = actor_id
        policy.updated_at = datetime.now(UTC)
    start, end = monthly_cycle()
    used, reserved = _usage_for_policy(db, policy, start, end)
    audit(
        db,
        tenant_id,
        actor_id,
        actor.role,
        "quota.policy_changed",
        policy.id,
        request_id,
        reason=("unlimited" if body.monthly_limit_units is None else str(body.monthly_limit_units)),
    )
    limit = policy.monthly_limit_units
    return QuotaScopeView(
        scope_type=body.scope_type,
        scope_id=scope_id,
        name=name,
        monthly_limit_units=limit,
        used_units=used,
        reserved_units=reserved,
        available_units=None if limit is None else max(0, limit - used - reserved),
        revision=policy.revision,
    )


def _ensure_usage(
    db: Session, policy: CreditQuotaPolicy, cycle_start: date, cycle_end: date
) -> CreditQuotaUsage:
    usage = db.scalar(
        select(CreditQuotaUsage)
        .where(CreditQuotaUsage.policy_id == policy.id, CreditQuotaUsage.cycle_start == cycle_start)
        .with_for_update()
    )
    if usage is None:
        usage = CreditQuotaUsage(
            id=uuid4(), policy_id=policy.id, cycle_start=cycle_start, cycle_end=cycle_end
        )
        db.add(usage)
        db.flush()
    return usage


def _available_lots(db: Session, account_id: UUID, now: datetime) -> list[tuple[CreditLot, int]]:
    lots = db.scalars(
        select(CreditLot)
        .where(
            CreditLot.account_id == account_id,
            CreditLot.remaining_units > 0,
            or_(CreditLot.expires_at.is_(None), CreditLot.expires_at > now),
        )
        .order_by(CreditLot.expires_at.asc().nulls_last(), CreditLot.created_at, CreditLot.id)
        .with_for_update()
    ).all()
    reserved = dict(
        db.execute(
            select(CreditReservationLot.lot_id, func.sum(CreditReservationLot.reserved_units))
            .join(CreditReservation, CreditReservation.id == CreditReservationLot.reservation_id)
            .where(
                CreditReservationLot.account_id == account_id,
                CreditReservation.status.in_(ACTIVE_RESERVATIONS),
            )
            .group_by(CreditReservationLot.lot_id)
        ).all()
    )
    return [(lot, max(0, lot.remaining_units - reserved.get(lot.id, 0))) for lot in lots]


def reserve_credits(
    db: Session,
    tenant_id: UUID,
    membership_id: UUID,
    actor_id: UUID,
    department_id: UUID | None,
    amount_units: int,
    *,
    idempotency_key: str,
    request_id: str | None = None,
    now: datetime | None = None,
) -> CreditReservation:
    """Reserve a shared-pool balance and all applicable monthly scopes in one transaction."""
    if amount_units <= 0 or amount_units > MAX_UNITS:
        raise ValueError("reservation must be a positive supported integer amount")
    if not idempotency_key or len(idempotency_key) > 120:
        raise ValueError("idempotency_key must contain 1 to 120 characters")
    tenant = get_tenant(db, tenant_id, lock=True)
    member = require_member(db, tenant, actor_id, "model.invoke")
    if member.id != membership_id:
        raise ApiError(403, "membership_changed", "The request membership is no longer active")
    if department_id is not None:
        assigned = db.scalar(
            select(MemberDepartment.department_id)
            .join(
                Department,
                (Department.tenant_id == MemberDepartment.tenant_id)
                & (Department.id == MemberDepartment.department_id),
            )
            .where(
                MemberDepartment.tenant_id == tenant_id,
                MemberDepartment.membership_id == member.id,
                MemberDepartment.department_id == department_id,
                Department.active.is_(True),
            )
        )
        if assigned is None:
            raise ApiError(403, "department_changed", "The request department is no longer assigned")
    account = db.scalar(
        select(CreditAccount).where(CreditAccount.tenant_id == tenant_id).with_for_update()
    )
    if account is None:
        raise ApiError(503, "credit_account_unavailable", "Credit account is not available")
    previous = db.scalar(
        select(CreditReservation)
        .where(CreditReservation.account_id == account.id, CreditReservation.idempotency_key == idempotency_key)
        .with_for_update()
    )
    if previous is not None:
        if (
            previous.tenant_id != tenant_id
            or previous.membership_id != member.id
            or previous.department_id != department_id
            or previous.reserved_units != amount_units
        ):
            raise ApiError(409, "reservation_idempotency_conflict", "The request key was used with different details")
        return previous

    moment = (now or datetime.now(UTC)).astimezone(UTC)
    cycle_start, cycle_end = monthly_cycle(moment)
    scopes: list[tuple[str, UUID | None]] = [("enterprise", None)]
    if department_id is not None:
        scopes.append(("department", department_id))
    scopes.append(("employee", member.id))
    policies = [db.scalar(_scope_filter(tenant_id, scope_type, scope_id).with_for_update())
                for scope_type, scope_id in scopes]
    usages: list[CreditQuotaUsage | None] = []
    for policy in policies:
        usage = _ensure_usage(db, policy, cycle_start, cycle_end) if policy else None
        if policy is not None and policy.monthly_limit_units is not None:
            used = usage.used_units
            reserved_now = usage.reserved_units
            if used + reserved_now + amount_units > policy.monthly_limit_units:
                raise ApiError(
                    409,
                    "quota_exceeded",
                    f"{QUOTA_LABELS[policy.scope_type]}本月可用额度不足，请联系企业管理员调整限额。",
                    headers={"X-Quota-Scope": policy.scope_type},
                )
        usages.append(usage)

    lots = _available_lots(db, account.id, moment)
    available = sum(available_units for _, available_units in lots)
    if available < amount_units:
        raise ApiError(402, "insufficient_enterprise_credits", "企业共享池可用积分不足，请联系企业管理员。")

    reservation = CreditReservation(
        id=uuid4(),
        account_id=account.id,
        tenant_id=tenant_id,
        membership_id=member.id,
        department_id=department_id,
        idempotency_key=idempotency_key,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
        reserved_units=amount_units,
        tenant_usage_id=usages[0].id if usages[0] else None,
        department_usage_id=(usages[1].id if department_id is not None and usages[1] else None),
        employee_usage_id=usages[-1].id if usages[-1] else None,
        request_id=request_id,
        status="reserved",
    )
    db.add(reservation)
    db.flush()
    for usage in usages:
        if usage is not None:
            usage.reserved_units += amount_units
            usage.updated_at = moment
    outstanding = amount_units
    for lot, available_units in lots:
        if outstanding == 0:
            break
        take = min(outstanding, available_units)
        if take:
            db.add(
                CreditReservationLot(
                    id=uuid4(),
                    reservation_id=reservation.id,
                    account_id=account.id,
                    lot_id=lot.id,
                    reserved_units=take,
                    settled_units=0,
                )
            )
            outstanding -= take
    db.flush()
    return reservation


def reserve_personal_credits(
    db: Session,
    workspace_id: UUID,
    actor_id: UUID,
    amount_units: int,
    *,
    idempotency_key: str,
    request_id: str | None = None,
    now: datetime | None = None,
) -> CreditReservation:
    """Reserve a personal balance without applying enterprise monthly limits."""
    if amount_units <= 0 or amount_units > MAX_UNITS:
        raise ValueError("reservation must be a positive supported integer amount")
    if not idempotency_key or len(idempotency_key) > 120:
        raise ValueError("idempotency_key must contain 1 to 120 characters")
    workspace = db.scalar(
        select(PersonalWorkspace).where(
            PersonalWorkspace.id == workspace_id, PersonalWorkspace.user_id == actor_id
        )
    )
    if workspace is None:
        raise ApiError(403, "personal_workspace_unavailable", "The personal workspace is unavailable")
    account = db.scalar(
        select(CreditAccount)
        .where(CreditAccount.personal_workspace_id == workspace_id)
        .with_for_update()
    )
    if account is None:
        raise ApiError(503, "credit_account_unavailable", "Credit account is not available")
    previous = db.scalar(
        select(CreditReservation)
        .where(CreditReservation.account_id == account.id, CreditReservation.idempotency_key == idempotency_key)
        .with_for_update()
    )
    if previous is not None:
        if (
            previous.personal_workspace_id != workspace_id
            or previous.reserved_units != amount_units
            or previous.tenant_id is not None
        ):
            raise ApiError(409, "reservation_idempotency_conflict", "The request key was used with different details")
        return previous
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    cycle_start, cycle_end = monthly_cycle(moment)
    lots = _available_lots(db, account.id, moment)
    if sum(available_units for _, available_units in lots) < amount_units:
        raise ApiError(402, "insufficient_personal_credits", "个人可用积分不足，请在账号设置中查看余额和在途预占。")
    reservation = CreditReservation(
        id=uuid4(),
        account_id=account.id,
        tenant_id=None,
        membership_id=None,
        personal_workspace_id=workspace_id,
        department_id=None,
        idempotency_key=idempotency_key,
        cycle_start=cycle_start,
        cycle_end=cycle_end,
        reserved_units=amount_units,
        request_id=request_id,
        status="reserved",
    )
    db.add(reservation)
    db.flush()
    outstanding = amount_units
    for lot, available_units in lots:
        if outstanding == 0:
            break
        take = min(outstanding, available_units)
        if take:
            db.add(
                CreditReservationLot(
                    id=uuid4(),
                    reservation_id=reservation.id,
                    account_id=account.id,
                    lot_id=lot.id,
                    reserved_units=take,
                    settled_units=0,
                )
            )
            outstanding -= take
    db.flush()
    return reservation


def mark_reservation_unknown(db: Session, reservation_id: UUID) -> CreditReservation:
    reservation = db.get(CreditReservation, reservation_id)
    if reservation is None:
        raise ApiError(404, "reservation_not_found", "Credit reservation not found")
    if reservation.tenant_id is not None:
        get_tenant(db, reservation.tenant_id, lock=True)
    db.scalar(select(CreditAccount).where(CreditAccount.id == reservation.account_id).with_for_update())
    reservation = db.scalar(
        select(CreditReservation)
        .where(CreditReservation.id == reservation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if reservation.status == "unknown":
        return reservation
    if reservation.status != "reserved":
        raise ApiError(409, "reservation_resolved", "The credit reservation has already been resolved")
    reservation.status = "unknown"
    return reservation


def _locked_reservation(db: Session, reservation_id: UUID) -> tuple[CreditReservation, CreditAccount]:
    snapshot = db.get(CreditReservation, reservation_id)
    if snapshot is None:
        raise ApiError(404, "reservation_not_found", "Credit reservation not found")
    if snapshot.tenant_id is not None:
        get_tenant(db, snapshot.tenant_id, lock=True)
    account = db.scalar(
        select(CreditAccount).where(CreditAccount.id == snapshot.account_id).with_for_update()
    )
    reservation = db.scalar(
        select(CreditReservation)
        .where(CreditReservation.id == reservation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if account is None or reservation is None:
        raise ApiError(404, "reservation_not_found", "Credit reservation not found")
    return reservation, account


def _adjust_usage(db: Session, reservation: CreditReservation, actual_units: int | None) -> None:
    usage_ids = sorted(
        {
            usage_id
            for usage_id in (
                reservation.tenant_usage_id,
                reservation.department_usage_id,
                reservation.employee_usage_id,
            )
            if usage_id is not None
        },
        key=str,
    )
    usages = db.scalars(
        select(CreditQuotaUsage)
        .where(CreditQuotaUsage.id.in_(usage_ids))
        .order_by(CreditQuotaUsage.id)
        .with_for_update()
    ).all() if usage_ids else []
    for usage in usages:
        if usage.reserved_units < reservation.reserved_units:
            raise ApiError(503, "quota_reservation_inconsistent", "The quota reservation could not be reconciled")
        usage.reserved_units -= reservation.reserved_units
        if actual_units is not None:
            usage.used_units += actual_units
        usage.updated_at = datetime.now(UTC)


def settle_reservation(
    db: Session,
    reservation_id: UUID,
    actual_units: int,
    *,
    actor_id: UUID | None = None,
    request_id: str | None = None,
) -> CreditLedgerEntry | None:
    """Settle at most the reserved amount. An overage stays reserved for reconciliation."""
    if actual_units < 0 or actual_units > MAX_UNITS:
        raise ValueError("actual usage must be a non-negative supported integer amount")
    reservation, account = _locked_reservation(db, reservation_id)
    if reservation.status == "settled":
        if reservation.settled_units != actual_units:
            raise ApiError(409, "reservation_settlement_conflict", "The request was settled with different usage")
        return db.scalar(
            select(CreditLedgerEntry).where(CreditLedgerEntry.reservation_id == reservation.id)
        )
    if reservation.status == "released":
        raise ApiError(409, "reservation_resolved", "A released reservation cannot be charged")
    if actual_units > reservation.reserved_units:
        raise ApiError(409, "reservation_overage", "Usage exceeds the reservation and requires reconciliation")
    allocations = db.scalars(
        select(CreditReservationLot)
        .where(CreditReservationLot.reservation_id == reservation.id)
        .order_by(CreditReservationLot.id)
        .with_for_update()
    ).all()
    remaining = actual_units
    charged: list[tuple[CreditReservationLot, CreditLot, int]] = []
    for item in allocations:
        lot = db.get(CreditLot, item.lot_id, with_for_update=True)
        amount = min(remaining, item.reserved_units)
        if amount and (lot is None or lot.remaining_units < amount):
            raise ApiError(503, "credit_reservation_inconsistent", "The reserved credit batch is unavailable")
        if lot is not None:
            charged.append((item, lot, amount))
        remaining -= amount
    if remaining:
        raise ApiError(503, "credit_reservation_inconsistent", "The reserved credit amount is incomplete")
    if account.balance_units < actual_units:
        raise ApiError(503, "credit_balance_inconsistent", "The reserved credit balance is unavailable")

    _adjust_usage(db, reservation, actual_units)
    reservation.status = "settled"
    reservation.settled_units = actual_units
    reservation.resolved_at = datetime.now(UTC)
    entry = None
    if actual_units:
        entry = CreditLedgerEntry(
            id=uuid4(),
            account_id=account.id,
            lot_id=None,
            entry_type="spend",
            amount_units=-actual_units,
            source_type="reservation",
            source_key=str(reservation.id),
            idempotency_key=f"settle:{reservation.id}",
            reservation_id=reservation.id,
            created_by=actor_id,
            request_id=request_id or reservation.request_id,
        )
        db.add(entry)
        account.balance_units -= actual_units
    for allocation, lot, amount in charged:
        allocation.settled_units = amount
        if amount:
            lot.remaining_units -= amount
    db.flush()
    if entry is not None:
        for allocation, _, amount in charged:
            if amount:
                db.add(
                    CreditSpendAllocation(
                        id=uuid4(),
                        account_id=account.id,
                        entry_id=entry.id,
                        lot_id=allocation.lot_id,
                        amount_units=amount,
                    )
                )
        db.flush()
    return entry


def release_reservation(
    db: Session,
    reservation_id: UUID,
    *,
    confirmed_not_sent: bool = False,
) -> CreditReservation:
    """Release a known-unsent request; unknown outcomes require explicit confirmation."""
    reservation, _ = _locked_reservation(db, reservation_id)
    if reservation.status == "released":
        return reservation
    if reservation.status == "settled":
        raise ApiError(409, "reservation_resolved", "A settled reservation cannot be released")
    if reservation.status == "unknown" and not confirmed_not_sent:
        raise ApiError(409, "reservation_outcome_unknown", "Confirm the request was not sent before releasing credits")
    _adjust_usage(db, reservation, None)
    reservation.status = "released"
    reservation.resolved_at = datetime.now(UTC)
    return reservation
