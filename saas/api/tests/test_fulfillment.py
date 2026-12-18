from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from saas_api import fulfillment
from saas_api.app import create_app
from saas_api.credits_models import CreditAccount, CreditLedgerEntry, CreditLot
from saas_api.membership_models import MembershipCreditCycle, MembershipSubscription
from saas_api.order_models import FulfillmentEvent
from saas_api.refund_models import PurchaseRefundReview
from saas_api.organizations.models import AuditEvent, Membership
from saas_api.products import ProductChange, publish_product, save_draft
from test_auth import credentials
from test_invitations import hidden
from test_products import product_values, web_login


def _product(engine, accounts, **values):
    actor = UUID(accounts["operator"]["id"])
    with Session(engine) as db, db.begin():
        item = save_draft(
            db,
            actor,
            uuid4().hex,
            None,
            ProductChange.model_validate(product_values(**values)),
        )
        publish_product(db, actor, uuid4().hex, item.id, 1)
        return item.id


def _api_login(client, email="employee@example.com"):
    response = client.post("/auth/login", json=credentials(email))
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _paid_order(client, headers, product_id, *, tenant_id=None):
    body = {"product_id": str(product_id), "request_key": str(uuid4())}
    if tenant_id:
        body["tenant_id"] = str(tenant_id)
    response = client.post(
        "/api/v1/orders",
        headers=headers,
        json=body,
    )
    assert response.status_code == 200, response.text
    order = response.json()
    payment_path = f"/api/v1/orders/{order['id']}/test-payment?result=paid"
    if tenant_id:
        payment_path += f"&tenant_id={tenant_id}"
    paid = client.post(payment_path, headers=headers)
    assert paid.status_code == 200, paid.text
    return order


def test_credit_pack_fulfillment_retries_after_restart_and_is_concurrent(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts)
    headers = _api_login(auth_client)
    order = _paid_order(auth_client, headers, product_id)
    factory = sessionmaker(engine)
    now = datetime.now(UTC)

    def fail_temporarily(*args, **kwargs):
        raise SQLAlchemyError("temporary database interruption")

    with monkeypatch.context() as patcher:
        patcher.setattr(fulfillment, "grant_credits", fail_temporarily)
        assert fulfillment.process_pending_fulfillment(factory, now=now) == 0
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, UUID(order["id"]))
        assert event and event.status == "pending"
        assert event.attempts == 1 and event.last_error == "temporary_database_error"

    # A fresh session factory simulates recovery after the API process restarts.
    restarted_factory = sessionmaker(engine)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: fulfillment.process_pending_fulfillment(
                    restarted_factory, now=now
                ),
                range(2),
            )
        )
    assert sum(results) == 1
    assert fulfillment.process_pending_fulfillment(restarted_factory, now=now) == 0

    with Session(engine) as db:
        event = db.get(FulfillmentEvent, UUID(order["id"]))
        account = db.get(CreditAccount, UUID(order["account_id"]))
        assert event and event.status == "issued" and event.attempts == 2
        assert account and account.balance_units == 1_107_500
        assert db.scalar(
            select(func.count()).select_from(CreditLot).where(
                CreditLot.account_id == account.id
            )
        ) == 2
        entries = db.scalars(
            select(CreditLedgerEntry).where(CreditLedgerEntry.account_id == account.id)
        ).all()
        assert {(row.source_type, row.amount_units) for row in entries} == {
            ("purchase_package", 1_002_500),
            ("purchase_gift", 105_000),
        }
        assert all(row.created_by == UUID(accounts["employee"]["id"]) for row in entries)


def test_membership_first_period_scheduled_gift_cancel_and_expiry(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(
        engine,
        accounts,
        sku="monthly-fulfillment-test",
        kind="monthly_membership",
        audience="personal",
        name="标准月会员",
        credit_points="0",
        gift_points="300",
        duration_days="30",
    )
    headers = _api_login(auth_client)
    factory = sessionmaker(engine)
    start = datetime.now(UTC)
    first_order = _paid_order(auth_client, headers, product_id)
    assert fulfillment.process_pending_fulfillment(factory, now=start) == 1

    with Session(engine) as db:
        subscription = db.scalar(select(MembershipSubscription))
        assert subscription and subscription.status == "active"
        assert subscription.current_period == 1
        first_end = subscription.current_period_end
        first_cycle = db.scalar(
            select(MembershipCreditCycle).where(
                MembershipCreditCycle.order_id == UUID(first_order["id"])
            )
        )
        assert first_cycle and first_cycle.status == "issued"
        assert first_cycle.period_start == start

    current = auth_client.get("/api/v1/memberships", headers=headers)
    assert current.status_code == 200, current.text
    assert current.json()[0]["status"] == "active"
    assert current.json()[0]["gift_status"] == "issued"
    assert current.json()[0]["current_period"] == 1

    second_order = _paid_order(auth_client, headers, product_id)
    renewal_time = start + timedelta(days=2)
    assert fulfillment.process_pending_fulfillment(factory, now=renewal_time) == 1
    with Session(engine) as db:
        subscription = db.scalar(select(MembershipSubscription))
        second_cycle = db.scalar(
            select(MembershipCreditCycle).where(
                MembershipCreditCycle.order_id == UUID(second_order["id"])
            )
        )
        assert subscription and subscription.current_period == 2
        assert subscription.current_period_start == first_end
        assert subscription.current_period_end == first_end + timedelta(days=30)
        assert second_cycle and second_cycle.status == "scheduled"
        assert second_cycle.period_start == first_end

    before_due = fulfillment.process_pending_fulfillment(
        factory, now=first_end - timedelta(seconds=1)
    )
    assert before_due == 0
    due = fulfillment.process_pending_fulfillment(factory, now=first_end)
    assert due >= 1
    assert fulfillment.process_pending_fulfillment(factory, now=first_end) == 0
    with Session(engine) as db:
        second_cycle = db.scalar(
            select(MembershipCreditCycle).where(
                MembershipCreditCycle.order_id == UUID(second_order["id"])
            )
        )
        assert second_cycle and second_cycle.status == "issued"
        assert db.scalar(
            select(func.count())
            .select_from(CreditLedgerEntry)
            .where(CreditLedgerEntry.source_type == "membership_gift")
        ) == 2
        assert db.scalar(
            select(CreditAccount.balance_units).where(
                CreditAccount.id == subscription.account_id
            )
        ) == 6_000_000

    web_login(auth_client, "operator@example.com")
    trace = auth_client.get("/ops/reconciliation", params={"q": str(second_cycle.credit_entry_id)})
    assert second_order["id"] in trace.text and "会员第 2 期" in trace.text
    assert first_order["id"] not in trace.text and "会员周期赠分" in trace.text
    web_login(auth_client, "employee@example.com")
    page = auth_client.get("/account/orders")
    assert "会员状态" in page.text and "本期赠送 300 积分 · 已发放" in page.text
    assert "关闭会员续期" in page.text
    subscription_id = current.json()[0]["id"]
    cancelled = auth_client.post(
        f"/account/memberships/{subscription_id}/cancel",
        data={"csrf": hidden(page, "csrf")},
        follow_redirects=False,
    )
    assert cancelled.status_code == 303
    assert cancelled.headers["location"] == "/account/orders"
    latest = auth_client.get("/api/v1/memberships", headers=headers).json()[0]
    assert latest["status"] == "cancelled"
    assert datetime.fromisoformat(latest["current_period_end"]) == first_end + timedelta(days=30)

    end = first_end + timedelta(days=30)
    fulfillment.process_pending_fulfillment(factory, now=end + timedelta(seconds=1))
    latest = auth_client.get("/api/v1/memberships", headers=headers).json()[0]
    assert latest["status"] == "expired"
    with Session(engine) as db:
        subscription = db.get(MembershipSubscription, UUID(subscription_id))
        assert subscription and subscription.status == "expired"
        assert db.scalar(
            select(CreditAccount.balance_units).where(
                CreditAccount.id == subscription.account_id
            )
        ) == 6_000_000


def test_membership_cannot_be_cancelled_by_another_account(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(
        engine,
        accounts,
        sku="monthly-private-test",
        kind="monthly_membership",
        audience="personal",
        name="个人月会员",
        credit_points="0",
        gift_points="100",
        duration_days="30",
    )
    headers = _api_login(auth_client)
    order = _paid_order(auth_client, headers, product_id)
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 1
    subscription_id = auth_client.get(
        "/api/v1/memberships", headers=headers
    ).json()[0]["id"]
    another = _api_login(auth_client, "other@example.com")
    denied = auth_client.post(
        f"/api/v1/memberships/{subscription_id}/cancel", headers=another
    )
    assert denied.status_code == 404
    assert auth_client.get(
        f"/api/v1/orders/{order['id']}", headers=another
    ).status_code == 404


def test_permanent_fulfillment_error_moves_to_manual_review(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts, sku="integrity-error-test")
    headers = _api_login(auth_client)
    order = _paid_order(auth_client, headers, product_id)

    def fail_permanently(*args, **kwargs):
        raise IntegrityError("grant", {}, Exception("duplicate source"))

    with monkeypatch.context() as patcher:
        patcher.setattr(fulfillment, "grant_credits", fail_permanently)
        assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 0
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, UUID(order["id"]))
        assert event and event.status == "review"
        assert event.attempts == 1 and event.last_error == "database_integrity_error"
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 0


def test_operator_retries_reviewed_fulfillment_once_from_reconciliation(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts, sku="operator-retry-test")
    headers = _api_login(auth_client)
    order = _paid_order(auth_client, headers, product_id)

    def fail_permanently(*args, **kwargs):
        raise IntegrityError("grant", {}, Exception("duplicate source"))

    with monkeypatch.context() as patcher:
        patcher.setattr(fulfillment, "grant_credits", fail_permanently)
        assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 0
    order_id = UUID(order["id"])
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, order_id)
        assert event and event.status == "review"
        assert event.last_error == "database_integrity_error"

    web_login(auth_client, "operator@example.com")
    page = auth_client.get("/ops/reconciliation", params={"q": order["id"]})
    assert page.status_code == 200
    assert "待核对原因 database_integrity_error" in page.text
    assert "确认后重试发放" in page.text
    csrf = hidden(page, "csrf")
    retry_path = f"/ops/reconciliation/orders/{order_id}/retry"
    assert auth_client.post(retry_path, data={"csrf": "bad", "reason": "核实"}).status_code == 403
    no_reason = auth_client.post(retry_path, data={"csrf": csrf, "reason": " "})
    assert no_reason.status_code == 422 and "核对说明" in no_reason.text
    with Session(engine) as db, db.begin():
        db.add(
            PurchaseRefundReview(
                order_id=order_id,
                channel="manual",
                external_refund_id="pending-review",
                refund_amount="9.9000",
                currency="CNY",
                reason="待退款核对",
                opened_by=UUID(accounts["operator"]["id"]),
                request_id=uuid4().hex,
            )
        )
    held = auth_client.post(
        f"/ops/reconciliation/orders/{order_id}/retry",
        data={"csrf": csrf, "reason": "不应绕过退款核对"},
        follow_redirects=False,
    )
    assert held.status_code == 409
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, order_id)
        assert event and event.status == "review"
    with Session(engine) as db, db.begin():
        review = db.scalar(
            select(PurchaseRefundReview).where(
                PurchaseRefundReview.order_id == order_id
            )
        )
        review.status = "rejected"
    def retry_once(_):
        return auth_client.post(
            retry_path, data={"csrf": csrf, "reason": "已确认数据约束已修复"},
            follow_redirects=False,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(retry_once, range(2)))
    assert sorted(item.status_code for item in responses) == [303, 409]
    result = next(item for item in responses if item.status_code == 303)
    assert result.status_code == 303 and f"q={order_id}" in result.headers["location"]
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, order_id)
        action = db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "order.fulfillment_retried",
                AuditEvent.object_id == order_id,
            )
        )
        assert event and event.status == "pending"
        assert event.last_error == "database_integrity_error"
        assert action and action.actor_id == UUID(accounts["operator"]["id"])
        assert action.reason == "已确认数据约束已修复"
    duplicate = auth_client.post(
        f"/ops/reconciliation/orders/{order_id}/retry",
        data={"csrf": csrf, "reason": "重复点击"},
        follow_redirects=False,
    )
    assert duplicate.status_code == 409
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 1
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, order_id)
        assert event and event.status == "issued" and event.attempts == 2
        entries = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.source_key == str(order_id))).all()
        assert len(entries) == 2
    for identifier in (entries[0].id, entries[1].request_id, action.request_id):
        trace = auth_client.get("/ops/reconciliation", params={"q": str(identifier)})
        assert "已发放" in trace.text and "购包赠分" in trace.text and str(order_id) in trace.text
        assert all(str(entry.id) in trace.text for entry in entries)
    history = auth_client.get("/ops/audit", params={"object_id": str(order_id)})
    assert history.text.count("重试订单权益发放") == 1 and action.request_id in history.text
    # Even a stale review state must never grant the same benefits again.
    with Session(engine) as db, db.begin():
        db.get(FulfillmentEvent, order_id).status = "review"
    assert "已有发放流水" in retry_once(0).text


def test_current_enterprise_admin_can_cancel_membership_for_shared_account(
    auth_client, organization, monkeypatch
):
    engine, accounts, tenant_id, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(
        engine,
        accounts,
        sku="enterprise-membership-test",
        kind="monthly_membership",
        audience="enterprise",
        name="企業月會員",
        credit_points="0",
        gift_points="500",
        duration_days="30",
    )
    admin_headers = _api_login(auth_client, "admin@example.com")
    order = _paid_order(
        auth_client, admin_headers, product_id, tenant_id=tenant_id
    )
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 1
    subscription_id = auth_client.get(
        "/api/v1/memberships", headers=admin_headers, params={"tenant_id": tenant_id}
    ).json()[0]["id"]

    registered = auth_client.post(
        "/auth/register", json=credentials("billing@example.com")
    )
    assert registered.status_code == 201, registered.text
    with Session(engine) as db, db.begin():
        db.add(
            Membership(
                id=uuid4(),
                tenant_id=tenant_id,
                user_id=UUID(registered.json()["id"]),
                role="admin",
            )
        )

    current_admin = _api_login(auth_client, "billing@example.com")
    listed = auth_client.get(
        "/api/v1/memberships", headers=current_admin, params={"tenant_id": tenant_id}
    )
    assert listed.status_code == 200 and listed.json()[0]["id"] == subscription_id
    cancelled = auth_client.post(
        f"/api/v1/memberships/{subscription_id}/cancel",
        headers=current_admin,
        params={"tenant_id": tenant_id},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

    employee = _api_login(auth_client)
    denied = auth_client.post(
        f"/api/v1/memberships/{subscription_id}/cancel",
        headers=employee,
        params={"tenant_id": tenant_id},
    )
    assert denied.status_code == 403
    assert auth_client.get(
        f"/api/v1/orders/{order['id']}",
        headers=current_admin,
        params={"tenant_id": tenant_id},
    ).status_code == 404


def test_fulfillment_worker_is_started_and_stopped_by_lifespan(
    organization, monkeypatch
):
    monkeypatch.setenv("SAAS_FULFILLMENT_WORKER", "1")
    with TestClient(create_app()) as client:
        app = client.app
        assert client.get("/health/fulfillment").json() == {"status": "enabled"}
    assert app.state.fulfillment_worker is None
