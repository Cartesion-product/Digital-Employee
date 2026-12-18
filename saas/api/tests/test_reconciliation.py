"""Operator-only recovery with signed payments and an interrupted local provider."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.credits import grant_credits
from saas_api.credits_models import CreditAccount, CreditLedgerEntry
from saas_api.model_calls import ModelCall
from saas_api.order_models import PaymentCallbackFailure
from saas_api.organizations.models import AuditEvent
from saas_api.quota_models import CreditReservation
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in
from test_model_calls import DATA, KEY, PROMPT, configure
from test_orders import callback, notice

pytest_plugins = ("test_model_calls", "test_orders")

ROOT = "/ops/reconciliation"


@pytest.fixture
def interrupted_call(auth_client, organization, provider):
    engine, accounts, *_ = organization
    path, values = configure(auth_client, engine, provider[0])
    rate = {"csrf": values["csrf"], "revision": 2, "input_points": "1", "output_points": "2"}
    assert auth_client.post(path + "/rates", data=rate).status_code == 200
    with Session(engine) as db, db.begin():
        account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == UUID(accounts["employee"]["personal_workspace_id"])
        ))
        grant_credits(db, account.id, Decimal(20), source_type="test", source_key="opening",
                      idempotency_key="test-interruption")
    headers = signed_in(auth_client, "employee@example.com")
    task = auth_client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()["task_id"]
    response = auth_client.post(f"/api/v1/tasks/{task}/chat/completions", headers=headers, json={
        "model": DATA["code"], "stream": True,
        "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": "cut"}],
    })
    assert response.status_code == 200
    return UUID(response.headers["X-Request-ID"]), path, rate


def test_cut_preview_concurrent_settlement_and_ledger_search(auth_client, organization, provider, interrupted_call):
    engine, accounts, *_ = organization
    ref, path, rate = interrupted_call
    client = auth_client
    base = f"/ops/calls/{ref}"
    assert client.post(path + "/rates", data={**rate, "revision": 3, "input_points": "99"}).status_code == 200
    page = client.get(ROOT, params={"q": "remote-id-5"})
    assert str(ref) in page.text and "流式响应未结束" in page.text and "用量待核对" in page.text
    assert "释放预占" not in page.text and PROMPT not in page.text and KEY not in page.text
    csrf = hidden(page, "csrf")
    usage = {"csrf": csrf, "input_tokens": "130", "output_tokens": "15"}
    assert client.post(base + "/preview", data={**usage, "csrf": "bad"}).status_code == 403
    assert client.post(base + "/release", data={"csrf": csrf, "confirmed_not_sent": "yes"}).status_code == 422
    overage = client.post(base + "/preview", data={**usage, "input_tokens": "10000000"})
    assert overage.status_code == 409 and "超出预占" in overage.text and "确认按原费率结算" not in overage.text
    preview = client.post(base + "/preview", data=usage)
    assert "锁定费率 v3" in preview.text and "结算后释放" in preview.text
    assert client.post(base + "/reconcile", data=usage).status_code == 409
    usage["confirmed_units"] = hidden(preview, "confirmed_units")
    assert usage["confirmed_units"] == "2"
    with Session(engine) as db, db.begin():
        call = db.get(ModelCall, ref)
        assert call.billing_state == "unknown" and call.state == "interrupted"
        assert not db.scalar(select(CreditLedgerEntry).where(CreditLedgerEntry.entry_type == "spend"))
        call.state = "running"
    assert client.post(base + "/preview", data=usage).status_code == 409
    assert client.post(base + "/reconcile", data=usage).status_code == 409
    assert client.post(base + "/release", data={"csrf": csrf, "confirmed_not_sent": "yes"}).status_code == 409
    with Session(engine) as db, db.begin():
        db.get(ModelCall, ref).state = "interrupted"

    def resolve(_):
        return client.post(base + "/reconcile", data=usage, follow_redirects=False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(resolve, range(2)))
    assert sorted(result.status_code for result in results) == [303, 409]
    assert len(provider[1]) == 1
    with Session(engine) as db, db.begin():
        call = db.get(ModelCall, ref)
        assert call.usage["operator_reconciled"] and call.charged_units == 2
        reservation = db.get(CreditReservation, call.reservation_id)
        assert reservation.status == "settled" and reservation.settled_units == 2
        entry = db.scalars(select(CreditLedgerEntry).where(CreditLedgerEntry.entry_type == "spend")).one()
        assert entry.amount_units == -2
        event = db.scalars(select(AuditEvent).where(AuditEvent.object_id == ref)).one()
        assert event.actor_id == UUID(accounts["operator"]["id"]) and entry.request_id == event.request_id
        refs = (entry.id, entry.request_id, reservation.id, ref.hex)
        call.charged_units = 9999
    for identifier in refs:
        trace = client.get(ROOT, params={"q": str(identifier)})
        assert str(ref) in trace.text and "实扣 0.0002 分" in trace.text and "0.9999 分" not in trace.text
        assert "130 / 15" in trace.text and "人工核实" in trace.text
    assert "按核实用量结算模型调用" in client.get("/ops/audit", params={"object_id": str(ref)}).text
    assert "账本差异" in client.get(ROOT).text
    with Session(engine) as db, db.begin():
        db.get(ModelCall, ref).charged_units = 2
    assert str(ref) not in client.get(ROOT).text
    assert str(ref) in client.get(ROOT, params={"history": 1}).text


@pytest.mark.parametrize("role", ["admin", "employee"])
def test_operator_scope_including_direct_form_posts(auth_client, organization, role):
    page = web_login(auth_client, f"{role}@example.com")
    csrf = hidden(page, "csrf")
    assert auth_client.get(ROOT + "?history=1").status_code == 403
    assert auth_client.post(f"{ROOT}/orders/{uuid4()}/retry", data={"csrf": csrf, "reason": "核实"}).status_code == 403
    for action in ("preview", "reconcile", "release"):
        assert auth_client.post(f"/ops/calls/{uuid4()}/{action}", data={"csrf": csrf}).status_code == 403


def test_rejected_receipts_paged_and_counted(auth_client, organization, shop):
    engine = organization[0]
    event = notice({"id": str(uuid4()), "payment_id": str(uuid4()), "amount": "5", "currency": "CNY"})
    assert callback(auth_client, event).status_code == 404
    with Session(engine) as db, db.begin():
        for _ in range(52):
            db.add(PaymentCallbackFailure(
                order_id=UUID(event["order_id"]), payment_id=UUID(event["payment_id"]), event_id=uuid4(),
                currency="CNY", amount=Decimal(5), result="paid", request_id=uuid4().hex,
                outcome_code="payment_not_found",
            ))
    web_login(auth_client, "operator@example.com")
    first = auth_client.get(ROOT)
    assert "<strong>53</strong>" in first.text and "第 1 / 4 页" in first.text
    assert first.text.count("通知被拒") == 15
    last = auth_client.get(ROOT, params={"failures": 4})
    assert last.text.count("通知被拒") == 8 and event["event_id"] in last.text
