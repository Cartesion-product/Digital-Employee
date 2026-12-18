from secrets import token_hex
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from saas_api.catalog import PlatformModel
from saas_api.fulfillment import process_pending_fulfillment
from saas_api.model_calls import ModelCall
from test_fulfillment import _api_login, _paid_order, _product
from test_model_calls import DATA, configure
from test_products import web_login

pytest_plugins = ("test_model_calls",)


def test_purchases_recover_and_only_show_current_buyer_and_payer(auth_client, organization, monkeypatch):
    client = auth_client
    engine, accounts, tenant, other, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    pack = _product(engine, accounts)
    plan = _product(engine, accounts, sku="member", kind="monthly_membership", name="标准月会员",
                    credit_points="0", gift_points="300", duration_days="30", audience="personal")
    admin = _api_login(client, "admin@example.com")
    employee = _api_login(client)
    params = {"tenant_id": str(tenant)}
    url = "/api/v1/purchases"
    assert client.get(url, headers=employee, params=params).status_code == 403
    assert client.get(url, headers=admin, params={"tenant_id": str(other)}).status_code == 404
    personal = _paid_order(client, admin, plan)
    old_pending = set()
    for _ in range(51):
        created = client.post("/api/v1/orders", headers=admin, json={
            "product_id": str(pack), "tenant_id": str(tenant), "request_key": str(uuid4()),
        })
        assert created.status_code == 200
        old_pending.add(created.json()["id"])
    shared = _paid_order(client, admin, pack, tenant_id=tenant)
    pending = client.get(url, headers=admin, params=params).json()
    assert [item["id"] for item in pending["products"]] == [str(pack)]
    assert next(item for item in pending["orders"] if item["id"] == shared["id"])["fulfillment_status"] == "pending"
    assert old_pending <= {item["id"] for item in pending["orders"]}
    assert client.get(url, headers=admin, params={"order_id": shared["id"]}).status_code == 404
    assert client.get(url, headers=employee, params={"order_id": personal["id"]}).status_code == 404
    assert process_pending_fulfillment(sessionmaker(engine)) == 2
    for query, order, total in ((params, shared, 1107500), ({}, personal, 3000000)):
        data = client.get(url, headers=admin, params={**query, "order_id": order["id"]}).json()
        assert data["test_payment"] and data["buyer_id"] == accounts["admin"]["id"]
        assert data["orders"][0]["id"] == order["id"] and data["orders"][0]["fulfillment_status"] == "issued"
        assert sum(lot["remaining_units"] for lot in data["lots"]) == total
        ledger = client.get("/api/v1/credits/entries", params=query, headers=admin).json()
        assert sum(item["amount_units"] for item in ledger["items"]) == total
    assert data["membership"]["gift_status"] == "issued"
    monkeypatch.delenv("SAAS_TEST_PAYMENT_MODE")
    assert not client.get(url, headers=admin).json()["test_payment"]
    path = f"/enterprise/{tenant}/billing"
    web_login(client, "employee@example.com")
    assert client.get(path).status_code == 403
    web_login(client, "admin@example.com")
    page = client.get(path)
    assert page.status_code == 200
    assert shared["id"] in page.text and personal["id"] not in page.text
    assert f'/account/orders?tenant_id={tenant}' in page.text and "购买赠分" in page.text


def test_usage_facets_match_actual_spend_and_keep_unknown_separate(
    auth_client, organization, provider, monkeypatch
):
    client = auth_client
    engine, accounts, tenant, other, department, _, member, *_ = organization
    monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", token_hex(32))
    monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
    admin, employee = _api_login(client, "admin@example.com"), _api_login(client)
    _paid_order(client, admin, _product(engine, accounts), tenant_id=tenant)
    process_pending_fulfillment(sessionmaker(engine))
    _, form = configure(client, engine, provider[0])
    with Session(engine) as db:
        model_id = db.scalar(select(PlatformModel.id).where(PlatformModel.code == DATA["code"]))
    rate = {"csrf": form["csrf"], "revision": "2", "input_points": "1", "output_points": "2"}
    assert client.post(f"/ops/models/{model_id}/rates", data=rate).status_code == 200
    scope = {"kind": "enterprise", "tenant_id": str(tenant), "membership_id": str(member),
             "department_id": str(department)}
    task = client.post("/api/v1/tasks", headers=employee, json={
        "request_id": str(uuid4()), "space": scope,
    }).json()["task_id"]
    for content in ("enterprise", "error"):
        reply = client.post(f"/api/v1/tasks/{task}/chat/completions", headers=employee, json={
            "model": DATA["code"], "messages": [{"role": "user", "content": content}], "max_tokens": 900,
        })
        if content == "enterprise":
            assert reply.status_code == 200
            with Session(engine) as db, db.begin():
                call = db.get(ModelCall, UUID(reply.headers["X-Request-ID"]))
                date = call.started_at.date().isoformat()
                call.charged_units = 999  # A denormalized call summary cannot change the ledger total.
    url = f"/api/v1/tenants/{tenant}/usage/calls"
    assert client.get(url, headers=employee).status_code == 403
    assert client.get(f"/api/v1/tenants/{other}/usage/calls", headers=admin).status_code == 404
    filters = {"membership_id": str(member), "department_id": str(department), "task_id": task,
               "model": DATA["code"], "start": date, "end": date}
    response = client.get(url, params=filters, headers=admin)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["calls"] == 2 and report["spent_units"] == 2 and report["reserved_units"] > 0
    assert report["groups"][0]["spent_units"] == 2 and "request_body" not in response.text
    for key, value in (("model", "unknown"), ("membership_id", uuid4()), ("department_id", uuid4()),
                       ("task_id", uuid4()), ("end", "2000-01-01")):
        assert client.get(url, params={key: str(value)}, headers=admin).json()["calls"] == 0
    path = f"/enterprise/{tenant}/usage"
    web_login(client, "employee@example.com")
    assert client.get(path).status_code == 403
    web_login(client, "admin@example.com")
    page = client.get(path, params=filters)
    assert page.status_code == 200 and task in page.text and "待核对" in page.text
    assert "0.0002" in page.text and "employee@example.com" in page.text
    assert client.get(path, params={"start": "2026-01-01", "end": "2025-01-01"}).status_code == 422
