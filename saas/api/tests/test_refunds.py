"""M19b refund review, fulfillment holds and idempotent credit reversals."""

from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from saas_api import fulfillment
from saas_api.credits_models import CreditAccount, CreditLedgerEntry
from saas_api.order_models import FulfillmentEvent
from saas_api.products import ProductChange, publish_product, save_draft
from saas_api.quotas import reserve_personal_credits, settle_reservation
from test_auth import credentials
from test_fulfillment import _paid_order
from test_invitations import hidden, signed_in
from test_products import product_values, web_login


def _product(engine, accounts, **values):
    with Session(engine) as db, db.begin():
        item = save_draft(
            db,
            UUID(accounts["operator"]["id"]),
            uuid4().hex,
            None,
            ProductChange.model_validate(product_values(**values)),
        )
        publish_product(db, UUID(accounts["operator"]["id"]), uuid4().hex, item.id, 1)
        return item.id


def _login(client, email):
    response = client.post("/auth/login", json=credentials(email))
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _open(client, headers, order, **updates):
    body = {
        "order_id": order["id"],
        "channel": "manual",
        "external_refund_id": f"rf-{uuid4().hex}",
        "refund_amount": order["amount"],
        "currency": order["currency"],
        "reason": "测试退款核对",
        **updates,
    }
    response = client.post("/api/v1/ops/refunds", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response, body


def test_refund_review_holds_pending_fulfillment_and_replay_conflict(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts)
    employee = signed_in(auth_client, "employee@example.com")
    operator = signed_in(auth_client, "operator@example.com")
    order = _paid_order(auth_client, employee, product_id)

    created, body = _open(auth_client, operator, order)
    assert created.json()["status"] == "review"
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 0
    with Session(engine) as db:
        event = db.get(FulfillmentEvent, UUID(order["id"]))
        assert event and event.status == "pending"

    replay = auth_client.post("/api/v1/ops/refunds", headers=operator, json=body)
    assert replay.status_code == 201 and replay.json()["id"] == created.json()["id"]
    conflict = auth_client.post(
        "/api/v1/ops/refunds",
        headers=operator,
        json={**body, "refund_amount": "1.0000"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "refund_external_conflict"

    rejected = auth_client.post(
        f"/api/v1/ops/refunds/{created.json()['id']}/resolve",
        headers=operator,
        json={"action": "reject", "reason": "渠道未确认退款"},
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 1
    with Session(engine) as db:
        assert db.get(FulfillmentEvent, UUID(order["id"])).status == "issued"


def test_full_credit_pack_refund_reverses_both_grants_once_and_concurrently(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts)
    employee = signed_in(auth_client, "employee@example.com")
    operator = signed_in(auth_client, "operator@example.com")
    order = _paid_order(auth_client, employee, product_id)
    factory = sessionmaker(engine)
    assert fulfillment.process_pending_fulfillment(factory) == 1
    created, _ = _open(auth_client, operator, order)
    review_id = created.json()["id"]

    def resolve_once(_):
        return auth_client.post(
            f"/api/v1/ops/refunds/{review_id}/resolve",
            headers=operator,
            json={"action": "confirm", "reason": "已核实渠道全额退款"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(resolve_once, range(2)))
    assert all(response.status_code == 200 for response in responses)
    assert {response.json()["status"] for response in responses} == {"credits_reversed"}
    with Session(engine) as db:
        account = db.scalar(
            select(CreditAccount).where(
                CreditAccount.personal_workspace_id
                == UUID(accounts["employee"]["personal_workspace_id"])
            )
        )
        assert account and account.balance_units == 0
        entries = list(
            db.scalars(
                select(CreditLedgerEntry).where(
                    CreditLedgerEntry.account_id == account.id
                )
            )
        )
        assert sum(entry.entry_type == "reversal" for entry in entries) == 2
        assert (
            db.scalar(
                select(func.count())
                .select_from(CreditLedgerEntry)
                .where(CreditLedgerEntry.account_id == account.id)
            )
            == 4
        )

    replay = auth_client.post(
        f"/api/v1/ops/refunds/{review_id}/resolve",
        headers=operator,
        json={"action": "confirm", "reason": "重复确认"},
    )
    assert replay.status_code == 200 and replay.json()["status"] == "credits_reversed"
    web_login(auth_client, "operator@example.com")
    reversal = next(entry for entry in entries if entry.entry_type == "reversal")
    trace = auth_client.get("/ops/reconciliation", params={"q": str(reversal.id)})
    assert trace.text.count("退款冲正") == 2 and order["id"] in trace.text
    assert all(str(entry.id) in trace.text for entry in entries)


def test_refund_before_delivery_blocks_manual_retry(auth_client, organization, monkeypatch):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    order = _paid_order(auth_client, signed_in(auth_client, "employee@example.com"), _product(engine, accounts))
    operator = signed_in(auth_client, "operator@example.com")
    case, _ = _open(auth_client, operator, order)
    confirmed = auth_client.post(
        f"/api/v1/ops/refunds/{case.json()['id']}/resolve", headers=operator,
        json={"action": "confirm", "reason": "已核实原路退回"},
    )
    assert confirmed.json()["status"] == "credits_reversed"
    account = web_login(auth_client, "operator@example.com")
    page = auth_client.get("/ops/reconciliation", params={"q": order["id"]})
    assert "已确认退款" in page.text and "确认后重试发放" not in page.text
    result = auth_client.post(
        f"/ops/reconciliation/orders/{order['id']}/retry",
        data={"csrf": hidden(account, "csrf"), "reason": "退款后误点重试"},
    )
    assert result.status_code == 409 and "已退款" in result.text
    assert fulfillment.process_pending_fulfillment(sessionmaker(engine)) == 0
    with Session(engine) as db:
        assert db.get(FulfillmentEvent, UUID(order["id"])).last_error == "refunded_before_fulfillment"
        assert not db.scalar(select(CreditLedgerEntry.id))


def test_partial_and_membership_refunds_remain_manual_review(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    employee = signed_in(auth_client, "employee@example.com")
    operator = signed_in(auth_client, "operator@example.com")
    pack = _product(engine, accounts, sku="partial-refund-pack")
    pack_order = _paid_order(auth_client, employee, pack)
    factory = sessionmaker(engine)
    assert fulfillment.process_pending_fulfillment(factory) == 1
    partial, _ = _open(
        auth_client,
        operator,
        pack_order,
        external_refund_id="partial-1",
        refund_amount="1.0000",
    )
    denied = auth_client.post(
        f"/api/v1/ops/refunds/{partial.json()['id']}/resolve",
        headers=operator,
        json={"action": "confirm", "reason": "部分退款"},
    )
    assert denied.status_code == 409
    assert denied.json()["error"]["code"] == "partial_refund_requires_review"
    assert denied.json()["request_id"] == denied.headers["X-Request-ID"]
    assert (
        auth_client.get(
            f"/api/v1/ops/refunds/{partial.json()['id']}", headers=operator
        ).json()["status"]
        == "review"
    )

    membership = _product(
        engine,
        accounts,
        sku="membership-refund",
        kind="monthly_membership",
        credit_points="0",
        gift_points="100",
    )
    membership_order = _paid_order(auth_client, employee, membership)
    assert fulfillment.process_pending_fulfillment(factory) == 1
    case, _ = _open(
        auth_client, operator, membership_order, external_refund_id="member-1"
    )
    denied = auth_client.post(
        f"/api/v1/ops/refunds/{case.json()['id']}/resolve",
        headers=operator,
        json={"action": "confirm", "reason": "会员退款"},
    )
    assert denied.status_code == 409
    assert denied.json()["error"]["code"] == "membership_refund_requires_review"


def test_operator_refund_queue_is_available_in_same_origin_web(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts)
    employee = signed_in(auth_client, "employee@example.com")
    order = _paid_order(auth_client, employee, product_id)
    assert web_login(auth_client, "operator@example.com").status_code == 200
    page = auth_client.get("/ops/refunds")
    assert page.status_code == 200
    assert "退款人工核对" in page.text and "登记退款核对" in page.text
    response = auth_client.post(
        "/ops/refunds",
        data={
            "csrf": hidden(page, "csrf"),
            "order_id": order["id"],
            "channel": "manual",
            "external_refund_id": "web-refund-1",
            "refund_amount": order["amount"],
            "currency": order["currency"],
            "reason": "后台登记",
        },
        follow_redirects=False,
    )
    assert (
        response.status_code == 303 and response.headers["location"] == "/ops/refunds"
    )
    queue = auth_client.get("/ops/refunds")
    assert "web-refund-1" in queue.text and "待人工核对" in queue.text


def test_refund_confirmation_keeps_case_open_for_reserved_or_consumed_credits(
    auth_client, organization, monkeypatch
):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    product_id = _product(engine, accounts, sku="reserved-refund-pack")
    employee = signed_in(auth_client, "employee@example.com")
    operator = signed_in(auth_client, "operator@example.com")
    order = _paid_order(auth_client, employee, product_id)
    factory = sessionmaker(engine)
    assert fulfillment.process_pending_fulfillment(factory) == 1

    with Session(engine) as db, db.begin():
        reservation = reserve_personal_credits(
            db,
            UUID(accounts["employee"]["personal_workspace_id"]),
            UUID(accounts["employee"]["id"]),
            1_000,
            idempotency_key="refund-reserved",
        )
        reservation_id = reservation.id
    case, _ = _open(auth_client, operator, order, external_refund_id="reserved-1")
    blocked = auth_client.post(
        f"/api/v1/ops/refunds/{case.json()['id']}/resolve",
        headers=operator,
        json={"action": "confirm", "reason": "验证预占拦截"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "credit_already_consumed"
    with Session(engine) as db:
        assert (
            db.scalar(
                select(CreditLedgerEntry).where(
                    CreditLedgerEntry.source_type == "purchase_package",
                    CreditLedgerEntry.source_key == order["id"],
                )
            )
            is not None
        )
    with Session(engine) as db, db.begin():
        settle_reservation(db, reservation_id, 1_000)
    blocked_again = auth_client.post(
        f"/api/v1/ops/refunds/{case.json()['id']}/resolve",
        headers=operator,
        json={"action": "confirm", "reason": "验证已消费拦截"},
    )
    assert blocked_again.status_code == 409
    assert blocked_again.json()["error"]["code"] == "credit_already_consumed"
