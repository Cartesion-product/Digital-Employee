"""M15 checks for enterprise limits and durable credit reservations."""

from concurrent.futures import ThreadPoolExecutor
import re
from datetime import UTC, datetime
from decimal import Decimal
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from saas_api.credits import grant_credits
from saas_api.credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from saas_api.errors import ApiError
from saas_api.organizations.models import Department, Tenant
from saas_api.quota_models import CreditQuotaPolicy, CreditQuotaUsage, CreditReservation
from saas_api.quotas import (
    QuotaPolicyChange,
    member_quota_usage,
    monthly_cycle,
    quota_directory,
    release_reservation,
    reserve_credits,
    set_quota_policy,
    settle_reservation,
    mark_reservation_unknown,
)
from test_invitations import signed_in


def _account(engine, tenant_id):
    with Session(engine) as db:
        return db.scalar(select(CreditAccount).where(CreditAccount.tenant_id == tenant_id))


def _grant(engine, account_id, amount, key, *, expires_at=None):
    with Session(engine) as db, db.begin():
        return grant_credits(
            db,
            account_id,
            Decimal(amount),
            source_type="test",
            source_key=key,
            idempotency_key=key,
            expires_at=expires_at,
        ).id


def _set_limit(engine, tenant_id, admin_id, request_id, scope_type, limit, *, department_id=None, membership_id=None):
    with Session(engine) as db, db.begin():
        return set_quota_policy(
            db,
            tenant_id,
            admin_id,
            QuotaPolicyChange(
                scope_type=scope_type,
                department_id=department_id,
                membership_id=membership_id,
                monthly_limit_units=limit,
                expected_revision=0,
            ),
            request_id,
        )


def _reserve(engine, tenant_id, membership_id, actor_id, department_id, amount, key, *, now=None):
    with Session(engine) as db, db.begin():
        reservation = reserve_credits(
            db,
            tenant_id,
            membership_id,
            actor_id,
            department_id,
            amount,
            idempotency_key=key,
            request_id=key,
            now=now,
        )
        return reservation.id


def _scope(scopes, scope_type, scope_id=None):
    return next(
        item for item in scopes if item.scope_type == scope_type and item.scope_id == scope_id
    )


def test_monthly_limit_reserve_settle_and_personal_credit_isolation(auth_client, organization):
    client = auth_client
    engine, accounts, alpha, _, sales, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    admin_id = UUID(accounts["admin"]["id"])
    account = _account(engine, alpha)
    _grant(engine, account.id, "1000", "quota-pool")
    _set_limit(engine, alpha, admin_id, "enterprise-limit", "enterprise", 10_000_000)
    _set_limit(engine, alpha, admin_id, "department-limit", "department", 3_000_000, department_id=sales)
    _set_limit(engine, alpha, admin_id, "employee-limit", "employee", 800_000, membership_id=employee)

    reservation = _reserve(engine, alpha, employee, employee_id, sales, 500_000, "sample-request")
    with Session(engine) as db:
        usage = member_quota_usage(db, alpha, employee_id)
        assert _scope(usage.scopes, "enterprise").available_units == 9_500_000
        assert _scope(usage.scopes, "department", sales).available_units == 2_500_000
        assert _scope(usage.scopes, "employee", employee).available_units == 300_000
    balance = client.get(
        f"/api/v1/credits/balance?tenant_id={alpha}", headers=signed_in(client, "employee@example.com")
    ).json()
    assert balance["balance_units"] == 10_000_000
    assert balance["available_units"] == 9_500_000
    assert balance["reserved_units"] == 500_000

    with Session(engine) as db, db.begin():
        settled = settle_reservation(db, reservation, 120_000, actor_id=employee_id)
        assert settled is not None
    with Session(engine) as db:
        usage = member_quota_usage(db, alpha, employee_id)
        assert _scope(usage.scopes, "enterprise").available_units == 9_880_000
        assert _scope(usage.scopes, "enterprise").used_units == 120_000
        assert _scope(usage.scopes, "department", sales).available_units == 2_880_000
        assert _scope(usage.scopes, "employee", employee).available_units == 680_000
        assert _scope(usage.scopes, "employee", employee).reserved_units == 0
        account_after = db.get(CreditAccount, account.id)
        assert account_after.balance_units == 9_880_000
        entry = db.scalar(
            select(CreditLedgerEntry).where(CreditLedgerEntry.reservation_id == reservation)
        )
        assert entry is not None and entry.amount_units == -120_000
        assert db.scalar(
            select(CreditLedgerEntry).where(
                CreditLedgerEntry.account_id == account.id,
                CreditLedgerEntry.entry_type == "spend",
            )
        ) is not None

    api_balance = client.get(
        f"/api/v1/credits/balance?tenant_id={alpha}", headers=signed_in(client, "employee@example.com")
    ).json()
    assert api_balance["balance_units"] == api_balance["available_units"] == 9_880_000
    assert api_balance["reserved_units"] == 0
    personal_balance = client.get(
        "/api/v1/credits/balance", headers=signed_in(client, "employee@example.com")
    ).json()
    assert personal_balance["balance_units"] == 0
    assert client.get(
        f"/api/v1/credits/entries?tenant_id={alpha}", headers=signed_in(client, "employee@example.com")
    ).json()["items"][0]["entry_type"] == "spend"


def test_concurrent_reservations_allow_only_one_and_release_is_idempotent(auth_client, organization):
    engine, accounts, alpha, _, sales, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    admin_id = UUID(accounts["admin"]["id"])
    account = _account(engine, alpha)
    _grant(engine, account.id, "1000", "parallel-quota-pool")
    _set_limit(engine, alpha, admin_id, "parallel-enterprise", "enterprise", 10_000_000)
    _set_limit(engine, alpha, admin_id, "parallel-department", "department", 3_000_000, department_id=sales)
    _set_limit(engine, alpha, admin_id, "parallel-employee", "employee", 800_000, membership_id=employee)
    barrier = Barrier(2)

    def request(index):
        barrier.wait(timeout=10)
        try:
            return _reserve(engine, alpha, employee, employee_id, sales, 500_000, f"parallel-{index}")
        except ApiError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, (1, 2)))
    successes = [item for item in results if not isinstance(item, str)]
    assert len(successes) == 1
    assert sum(item == "quota_exceeded" for item in results) == 1

    reservation_id = successes[0]
    release_barrier = Barrier(2)

    def release_once():
        release_barrier.wait(timeout=10)
        with Session(engine) as db, db.begin():
            return release_reservation(db, reservation_id).status

    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(lambda _: release_once(), range(2)))
    assert states == ["released", "released"]
    with Session(engine) as db:
        usage = member_quota_usage(db, alpha, employee_id)
        assert all(item.reserved_units == 0 for item in usage.scopes)
        assert db.get(CreditAccount, account.id).balance_units == 10_000_000


def test_reservation_replay_unknown_outcome_overage_and_repeat_settlement(auth_client, organization):
    engine, accounts, alpha, _, _, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    account = _account(engine, alpha)
    _grant(engine, account.id, "100", "state-pool")
    first = _reserve(engine, alpha, employee, employee_id, None, 200_000, "state-key")
    replay = _reserve(engine, alpha, employee, employee_id, None, 200_000, "state-key")
    assert replay == first
    with pytest.raises(ApiError, match="different details"):
        _reserve(engine, alpha, employee, employee_id, None, 300_000, "state-key")

    with Session(engine) as db, db.begin():
        with pytest.raises(ApiError, match="exceeds the reservation"):
            settle_reservation(db, first, 200_001)
    with Session(engine) as db:
        assert db.get(CreditReservation, first).status == "reserved"
        assert db.get(CreditAccount, account.id).balance_units == 1_000_000

    with Session(engine) as db, db.begin():
        mark_reservation_unknown(db, first)
    with Session(engine) as db, db.begin():
        with pytest.raises(ApiError, match="Confirm the request was not sent"):
            release_reservation(db, first)
    settle_barrier = Barrier(2)

    def settle_once():
        settle_barrier.wait(timeout=10)
        with Session(engine) as db, db.begin():
            return settle_reservation(db, first, 120_000).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        settlement_ids = list(pool.map(lambda _: settle_once(), range(2)))
    assert settlement_ids[0] == settlement_ids[1]
    with Session(engine) as db, db.begin():
        duplicate = settle_reservation(db, first, 120_000)
        assert duplicate is not None and duplicate.amount_units == -120_000
    with Session(engine) as db:
        assert db.get(CreditAccount, account.id).balance_units == 880_000
        assert db.scalar(
            select(func.count()).select_from(CreditLedgerEntry).where(
                CreditLedgerEntry.reservation_id == first
            )
        ) == 1
        assert db.get(CreditReservation, first).status == "settled"

    unsent = _reserve(engine, alpha, employee, employee_id, None, 100_000, "unsent-key")
    with Session(engine) as db, db.begin():
        mark_reservation_unknown(db, unsent)
    with Session(engine) as db, db.begin():
        released = release_reservation(db, unsent, confirmed_not_sent=True)
        assert released.status == "released"
    with Session(engine) as db, db.begin():
        assert release_reservation(db, unsent).status == "released"


def test_limit_reduction_keeps_inflight_reservation_and_zero_blocks_new_work(auth_client, organization):
    engine, accounts, alpha, _, _, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    admin_id = UUID(accounts["admin"]["id"])
    account = _account(engine, alpha)
    _grant(engine, account.id, "100", "lower-limit-pool")
    _set_limit(engine, alpha, admin_id, "initial-limit", "employee", 800_000, membership_id=employee)
    reservation = _reserve(engine, alpha, employee, employee_id, None, 500_000, "inflight-before-lower")

    with Session(engine) as db, db.begin():
        set_quota_policy(
            db,
            alpha,
            admin_id,
            QuotaPolicyChange(
                scope_type="employee",
                membership_id=employee,
                monthly_limit_units=400_000,
                expected_revision=1,
            ),
            "lower-limit",
        )
    with Session(engine) as db:
        view = quota_directory(db, alpha, admin_id)
        employee_quota = _scope(view.scopes, "employee", employee)
        assert employee_quota.available_units == 0
        assert employee_quota.reserved_units == 500_000
    with Session(engine) as db, db.begin():
        settle_reservation(db, reservation, 120_000)
    with pytest.raises(ApiError) as denied:
        _reserve(engine, alpha, employee, employee_id, None, 300_000, "new-after-lower")
    assert denied.value.code == "quota_exceeded"
    assert denied.value.headers["X-Quota-Scope"] == "employee"

    with Session(engine) as db, db.begin():
        set_quota_policy(
            db,
            alpha,
            admin_id,
            QuotaPolicyChange(
                scope_type="employee",
                membership_id=employee,
                monthly_limit_units=0,
                expected_revision=2,
            ),
            "zero-limit",
        )
    with pytest.raises(ApiError) as denied:
        _reserve(engine, alpha, employee, employee_id, None, 1, "blocked-at-zero")
    assert denied.value.code == "quota_exceeded"
    assert denied.value.headers["X-Quota-Scope"] == "employee"

    with Session(engine) as db, db.begin():
        set_quota_policy(
            db,
            alpha,
            admin_id,
            QuotaPolicyChange(
                scope_type="employee",
                membership_id=employee,
                monthly_limit_units=None,
                expected_revision=3,
            ),
            "unlimited-limit",
        )
    unlimited = _reserve(engine, alpha, employee, employee_id, None, 1, "allowed-when-unlimited")
    with Session(engine) as db:
        assert db.get(CreditReservation, unlimited).status == "reserved"


def test_month_crossing_settlement_keeps_original_cycle_and_holds_expired_lots(auth_client, organization):
    engine, accounts, alpha, _, _, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    admin_id = UUID(accounts["admin"]["id"])
    account = _account(engine, alpha)
    expires_at = datetime(2026, 7, 1, tzinfo=UTC)
    _grant(engine, account.id, "10", "june-expiring", expires_at=expires_at)
    _set_limit(engine, alpha, admin_id, "cycle-limit", "employee", 800_000, membership_id=employee)
    june = datetime(2026, 6, 30, 23, 59, 0, tzinfo=UTC)
    reservation = _reserve(engine, alpha, employee, employee_id, None, 50_000, "june-request", now=june)
    with Session(engine) as db:
        snapshot = db.get(CreditReservation, reservation)
        assert snapshot.cycle_start.isoformat() == "2026-06-01"
        assert snapshot.cycle_end.isoformat() == "2026-07-01"

    with Session(engine) as db, db.begin():
        settle_reservation(db, reservation, 20_000)
    with Session(engine) as db:
        policy = db.scalar(
            select(CreditQuotaPolicy).where(
                CreditQuotaPolicy.tenant_id == alpha,
                CreditQuotaPolicy.scope_type == "employee",
            )
        )
        usage = db.scalar(
            select(CreditQuotaUsage).where(
                CreditQuotaUsage.policy_id == policy.id,
                CreditQuotaUsage.cycle_start == datetime(2026, 6, 1).date(),
            )
        )
        assert usage is not None and usage.used_units == 20_000 and usage.reserved_units == 0
        lot = db.scalar(select(CreditLot).where(CreditLot.account_id == account.id))
        assert lot.remaining_units == 80_000
        reservation_after = db.get(CreditReservation, reservation)
        assert reservation_after.cycle_start.isoformat() == "2026-06-01"
    with pytest.raises(ApiError, match="企业共享池可用积分不足"):
        _reserve(
            engine,
            alpha,
            employee,
            employee_id,
            None,
            1,
            "after-expiry",
            now=expires_at,
        )
    assert monthly_cycle(datetime(2026, 12, 31, 23, 59, tzinfo=UTC)) == (
        datetime(2026, 12, 1).date(), datetime(2027, 1, 1).date()
    )


def test_reservations_reject_foreign_tenants_suspended_enterprises_and_inactive_departments(
    auth_client, organization
):
    engine, accounts, alpha, beta, sales, _, employee = organization
    employee_id = UUID(accounts["employee"]["id"])
    with pytest.raises(ApiError, match="Enterprise not found"):
        _reserve(engine, beta, employee, employee_id, None, 1, "foreign-tenant")

    with Session(engine) as db, db.begin():
        db.execute(
            update(Department)
            .where(Department.tenant_id == alpha, Department.id == sales)
            .values(active=False)
        )
    with Session(engine) as db:
        listing = quota_directory(db, alpha, UUID(accounts["admin"]["id"]))
        assert all(scope.scope_id != sales for scope in listing.scopes)
    with pytest.raises(ApiError, match="department is no longer assigned"):
        _reserve(engine, alpha, employee, employee_id, sales, 1, "inactive-department")

    with Session(engine) as db, db.begin():
        db.execute(update(Tenant).where(Tenant.id == alpha).values(status="suspended"))
    with pytest.raises(ApiError, match="cannot perform this operation"):
        _reserve(engine, alpha, employee, employee_id, None, 1, "suspended-tenant")


def test_quota_api_and_management_page_enforce_role_and_tenant_scope(auth_client, organization):
    client = auth_client
    engine, accounts, alpha, beta, _, _, employee = organization
    admin_id = UUID(accounts["admin"]["id"])
    _set_limit(engine, alpha, admin_id, "web-employee-limit", "employee", 800_000, membership_id=employee)
    employee_headers = signed_in(client, "employee@example.com")
    admin_headers = signed_in(client, "admin@example.com")

    usage = client.get(f"/api/v1/tenants/{alpha}/usage", headers=employee_headers)
    assert usage.status_code == 200
    assert usage.json()["membership_id"] == str(employee)
    assert client.get(f"/api/v1/tenants/{alpha}/limits", headers=employee_headers).status_code == 403
    update = client.put(
        f"/api/v1/tenants/{alpha}/limits",
        headers=employee_headers,
        json={"scope_type": "enterprise", "monthly_limit_units": 1, "expected_revision": 0},
    )
    assert update.status_code == 403
    assert client.get(f"/api/v1/tenants/{beta}/usage", headers=employee_headers).status_code == 404
    assert client.get(f"/api/v1/tenants/{beta}/limits", headers=admin_headers).status_code == 404
    assert client.get(f"/api/v1/tenants/{alpha}/limits", headers=admin_headers).status_code == 200

    from test_enterprise_members import hidden, web_login

    assert web_login(client, "admin@example.com").status_code == 200
    path = f"/enterprise/{alpha}/limits"
    page = client.get(path)
    assert page.status_code == 200
    assert "每月按 UTC 自然月统计" in page.text and "销售部" in page.text
    assert "employee@example.com" in page.text
    saved = client.post(
        path,
        data={
            "csrf": re.search(r'<input[^>]*name="csrf"[^>]*value="([^"]+)"', page.text).group(1),
            "scope_type": "employee",
            "membership_id": str(employee),
            "expected_revision": "1",
            "monthly_limit": "0",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303 and saved.headers["location"] == path
    updated = client.get(path)
    assert "value=\"0\"" in updated.text

    assert web_login(client, "employee@example.com").status_code == 200
    assert client.get(path).status_code == 403
