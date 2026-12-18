import hmac
import json
import os
from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from saas_api.app import create_app
from saas_api.order_models import (
    FulfillmentEvent,
    PaymentCallbackFailure,
    PaymentReceipt,
    PaymentReplay,
    PurchaseOrder,
)
from saas_api.products import ProductChange, save_draft, publish_product
from test_auth import credentials, bearer
from test_invitations import hidden
from test_products import product_values, web_login

BASE = "/api/v1/orders"


def login(client, role="employee"):
    return bearer(
        client.post("/auth/login", json=credentials(f"{role}@example.com")).json()[
            "access_token"
        ]
    )


@pytest.fixture
def shop(organization, monkeypatch):
    engine, accounts, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    actor = UUID(accounts["operator"]["id"])
    with Session(engine) as db, db.begin():
        product = save_draft(
            db, actor, "test", None, ProductChange.model_validate(product_values())
        )
        publish_product(db, actor, "test", product.id, 1)
        return str(product.id)


def notice(order, **updates):
    return {
        "order_id": order["id"],
        "payment_id": order["payment_id"],
        "event_id": str(uuid4()),
        "result": "paid",
        "amount": order["amount"],
        "currency": order["currency"],
        **updates,
    }


def callback(client, event, *, valid=True):
    raw = json.dumps(event).encode()
    sig = hmac.digest(os.environ["SAAS_TEST_PAYMENT_KEY"].encode(), raw, "sha256").hex()
    return client.post(
        "/api/v1/payments/test/callback",
        content=raw,
        headers={"X-Payment-Signature": sig if valid else "invalid"},
    )


def test_snapshot_retry_and_account_permissions(
    auth_client, organization, shop, monkeypatch
):
    client = auth_client
    engine, accounts, alpha, beta, *_ = organization
    employee, admin = login(client), login(client, "admin")
    params = {"tenant_id": str(alpha)}
    data = {"product_id": shop, "request_key": str(uuid4())}
    assert client.get("/api/v1/products", headers=employee).json()[0]["id"] == shop
    assert (
        client.post(BASE, headers=employee, json={**data, **params}).status_code == 403
    )
    assert (
        client.post(
            BASE, headers=admin, json={**data, "tenant_id": str(beta)}
        ).status_code
        == 404
    )
    assert (
        client.post(BASE, headers=employee, json={**data, "amount": 1}).status_code
        == 422
    )

    def create(_):
        response = client.post(BASE, headers=admin, json={**data, **params})
        assert response.status_code == 200, response.text
        return response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(create, range(2)))
    assert a == b and a["beneficiary"] == "甲企业"
    assert client.post(BASE, headers=admin, json=data).status_code == 409
    path = f"{BASE}/{a['id']}"
    assert client.get(path, headers=admin).status_code == 404
    monkeypatch.delenv("SAAS_TEST_PAYMENT_MODE")
    disabled_simulation = client.post(
        path + "/test-payment", params={**params, "result": "paid"}, headers=admin
    )
    assert disabled_simulation.status_code == 503
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    assert client.get(path, params=params, headers=employee).status_code == 403
    assert client.get(BASE, headers=admin).json() == []
    actor = UUID(accounts["operator"]["id"])
    with Session(engine) as db, db.begin():
        product = save_draft(
            db,
            actor,
            "edit",
            UUID(shop),
            ProductChange.model_validate(
                product_values(
                    name="新版", price_amount="49", audience="personal", revision=2
                )
            ),
        )
        publish_product(db, actor, "publish", product.id, 1)
    assert client.get("/api/v1/products", headers=admin, params=params).json() == []
    assert client.post(BASE, headers=employee, json=data).status_code == 409
    assert create(0) == a
    assert a["snapshot"]["name"] == "入门积分包" and a["amount"] == "9.9000"
    with pytest.raises(DBAPIError), Session(engine) as db, db.begin():
        db.execute(update(PurchaseOrder).values(amount=1))
    assert (
        client.post(
            path + "/test-payment", params={**params, "result": "paid"}, headers=admin
        ).json()["fulfillment_status"]
        == "pending"
    )
    monkeypatch.delenv("SAAS_TEST_PAYMENT_KEY")
    item = client.get("/api/v1/products", headers=employee).json()[0]
    assert (
        client.post(
            BASE, headers=employee, json={**data, "product_id": item["id"]}
        ).status_code
        == 503
    )


def test_payment_validation_replay_and_restart(auth_client, organization, shop):
    engine, *_ = organization
    client = auth_client
    headers = login(client)
    data = {"product_id": shop, "request_key": str(uuid4())}
    order = client.post(BASE, headers=headers, json=data).json()
    event = notice(order)
    assert callback(client, event, valid=False).status_code == 403
    assert callback(client, notice(order, amount="1")).status_code == 409
    assert callback(client, notice(order, currency="USD")).status_code == 409
    assert callback(client, notice(order, payment_id=str(uuid4()))).status_code == 404
    path = f"{BASE}/{order['id']}"
    assert client.get(path, headers=headers).json()["payment_status"] == "pending"
    cancel = notice(order, result="cancelled")
    assert callback(client, cancel).json()["payment_status"] == "cancelled"
    assert client.get(path, headers=headers).json()["fulfillment_status"] == "none"
    assert callback(client, {**cancel, "result": "paid"}).status_code == 409
    late_settlement = notice(order)
    assert callback(client, late_settlement).json()["payment_status"] == "paid"
    concurrent_paid = notice(order)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(lambda e: callback(client, e), [event, event, concurrent_paid])
        )
    assert all(
        r.status_code == 200 and r.json()["payment_status"] == "paid" for r in results
    )
    late_cancel = notice(order, result="cancelled")
    assert callback(client, late_cancel).json()["payment_status"] == "paid"
    with TestClient(create_app()) as restarted:
        saved = restarted.get(path, headers=headers).json()
        assert (
            saved["payment_status"] == "paid"
            and saved["fulfillment_status"] == "pending"
        )
        replay = callback(restarted, event)
        assert replay.status_code == 200
    with Session(engine) as db:
        assert list(db.scalars(select(FulfillmentEvent.order_id))) == [
            UUID(order["id"])
        ]
        receipt_ids = set(
            db.scalars(
                select(PaymentReceipt.event_id).where(
                    PaymentReceipt.order_id == UUID(order["id"])
                )
            )
        )
        assert receipt_ids == {
            UUID(cancel["event_id"]),
            UUID(late_settlement["event_id"]),
            UUID(event["event_id"]),
            UUID(concurrent_paid["event_id"]),
            UUID(late_cancel["event_id"]),
        }
        failures = db.scalars(
            select(PaymentCallbackFailure).where(
                PaymentCallbackFailure.order_id == UUID(order["id"])
            )
        ).all()
        assert {item.outcome_code for item in failures} == {
            "payment_mismatch",
            "payment_not_found",
            "event_conflict",
        }
        assert len(failures) == 4
        assert all(item.request_id and item.amount > 0 for item in failures)
        repeated = db.get(PaymentReplay, UUID(event["event_id"]))
        assert repeated.repeats == 2 and repeated.request_id == replay.headers["X-Request-ID"]
    web_login(client, "operator@example.com")
    page = client.get("/ops/reconciliation", params={"q": order["id"]})
    assert page.status_code == 200
    assert "通知金额或币种与订单不符" in page.text
    assert order["payment_id"] in page.text and "运营对账" in page.text
    assert "X-Payment-Signature" not in page.text and "credential" not in page.text
    for identifier in (event["event_id"], repeated.request_id, failures[0].request_id):
        found = client.get("/ops/reconciliation", params={"q": identifier})
        assert order["id"] in found.text and "重复 2 次" in found.text
        assert event["event_id"] in found.text and repeated.request_id in found.text
    with pytest.raises(DBAPIError), Session(engine) as db, db.begin():
        db.execute(delete(PurchaseOrder).where(PurchaseOrder.id == UUID(order["id"])))
    with pytest.raises(DBAPIError), Session(engine) as db, db.begin():
        db.execute(
            update(PaymentReceipt)
            .where(PaymentReceipt.event_id == UUID(event["event_id"]))
            .values(result="cancelled")
        )
    with pytest.raises(DBAPIError), Session(engine) as db, db.begin():
        db.execute(
            delete(PaymentReceipt).where(
                PaymentReceipt.event_id == UUID(event["event_id"])
            )
        )


def test_browser_purchase_cancel_and_operator_lookup(auth_client, organization, shop):
    client = auth_client
    _, _, tenant, *_ = organization
    assert "购买与订单" in web_login(client, "employee@example.com").text
    assert client.get(f"/account/orders?tenant_id={tenant}").status_code == 403
    assert client.get("/ops/orders").status_code == 403
    assert client.get("/ops/reconciliation").status_code == 403
    catalog = client.get("/account/orders")
    data = {
        "csrf": hidden(catalog, "csrf"),
        "product_id": shop,
        "request_key": hidden(catalog, "request_key"),
    }
    assert (
        client.post("/account/orders", data={**data, "csrf": "bad"}).status_code == 403
    )
    order = client.post("/account/orders", data=data)
    assert "模拟支付成功" in order.text and "入门积分包" in order.text
    path = order.url.path
    assert (
        "已取消"
        in client.post(path + "/cancelled", data={"csrf": hidden(order, "csrf")}).text
    )
    assert (
        "已取消"
        in client.post(path + "/paid", data={"csrf": hidden(order, "csrf")}).text
    )
    web_login(client, "operator@example.com")
    assert client.get(path).status_code == 404
    operator = client.get("/ops/orders", params={"order_id": path.split("/")[-1]})
    assert "employee@example.com" in operator.text and "已取消" in operator.text
