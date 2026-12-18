import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from io import BytesIO
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from saas_api import inference
from saas_api.catalog import PlatformModel
from saas_api.credits import grant_credits
from saas_api.credits_models import CreditAccount, CreditLedgerEntry
from saas_api.quota_models import CreditReservation
from saas_api.model_calls import ModelCall, Recorder
from saas_api.organizations.models import AuditEvent, MemberDepartment
from saas_api.quotas import QuotaPolicyChange, set_quota_policy
from saas_api.vault import unseal
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in

KEY = "fictional-test-credential"
PROMPT = "系统指令：整理拜访记录 <b>原文</b> 🪶"
ANSWER = "客户要求下周回访。"
DATA = {
    "code": "sales-daily", "label": "销售助理", "provider": "本地演示",
    "upstream_model": "cloud/chat-v2", "api_key": KEY, "temperature": "0.35", "max_tokens": "600",
    "timeout": "30", "include_usage": "true", "top_p": "0.8",
}


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False).encode()


@pytest.fixture
def provider(monkeypatch):
    received = []

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.loads(data)
            mode = payload["messages"][-1]["content"]
            stream = payload["stream"]
            usage = {"prompt_tokens": 130, "completion_tokens": 15, "total_tokens": 145,
                     "prompt_tokens_details": {"cached_tokens": 89}, "completion_tokens_details": {"reasoning_tokens": 4}}
            self.send_response(429 if mode == "error" else 200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8" if stream else "application/json")
            self.send_header("X-Request-ID", "remote-id-5")
            self.end_headers()
            if mode == "error":
                raw = encoded({"error": {"message": "限流 " + KEY}})
            elif stream:
                raw = b"data: " + encoded({"choices": [{"delta": {"content": ANSWER}}]}) + b"\r\n\r\n"
                if mode != "cut":
                    raw += b"data: " + encoded({"choices": [{"finish_reason": "stop"}], "usage": usage})
                    raw += b"\n\ndata: [DONE]\n\n"
            else:
                raw = encoded({"id": "chat456", "model": "cloud/chat-v2.1",
                               "choices": [{"message": {"content": ANSWER}, "finish_reason": "stop"}], "usage": usage})
            received.append((self.path, self.headers["Authorization"] == f"Bearer {KEY}", data, raw))
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        monkeypatch.setenv("SAAS_MODEL_LOCAL_ORIGINS", url)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield url, received
        finally:
            server.shutdown()
            thread.join()


def configure(client, engine, url):
    for path, target in (("/ops/models/new", "new_model"), ("/ops/calls", "calls"), ("/ops/models", "models")):
        assert hidden(client.get(path), "next") == target
    web_login(client, "operator@example.com")
    csrf = hidden(client.get("/ops/models/new"), "csrf")
    data = {**DATA, "csrf": csrf, "base_url": url + "/chat/completions"}
    assert client.post("/ops/models", data=data).status_code == 200
    with Session(engine) as db:
        model = db.scalar(select(PlatformModel).where(PlatformModel.code == DATA["code"]))
        assert model.base_url == url and KEY.encode() not in model.key_ciphertext
        path = f"/ops/models/{model.id}"
    assert client.post(path, data={"csrf": csrf, "revision": 1, "action": "enable"}).status_code == 200
    return path, data


def test_edit_provider_requires_fresh_key_for_new_destination(auth_client, organization, provider):
    client = auth_client
    engine = organization[0]
    path, data = configure(client, engine, provider[0])
    page = client.get(path + "/edit")
    assert page.status_code == 200 and KEY not in page.text and "cloud/chat-v2" in page.text
    edit = path + "/configuration"
    data.update(revision=2, api_key="", label="新版")
    assert client.post(edit, data={**data, "base_url": "https://other.example/v1"}).status_code == 422
    for url in ["http://localhost/v1", "https://127.0.0.1/v1", "https://a.example?bad=1"]:
        invalid = client.post(edit, data={**data, "base_url": url, "api_key": KEY})
        assert invalid.status_code == 422 and KEY not in invalid.text
    assert client.post(edit, data={**data, "temperature": "4"}).status_code == 422
    assert client.post(edit, data=data).status_code == 200
    assert client.post(edit, data=data).status_code == 409
    assert client.post(edit, data={**data, "base_url": "https://other.example/v1",
                                   "revision": 3, "api_key": "rotated-key"}).status_code == 200
    with Session(engine) as db:
        model = db.get(PlatformModel, UUID(path.rsplit("/", 1)[1]))
        assert model.revision == 4 and model.label == "新版"
        assert model.base_url == "https://other.example/v1"
    web_login(client, "admin@example.com")
    assert client.get(path + "/edit").status_code == 403
    assert client.post(edit, data=data).status_code == 403


def test_operator_can_try_a_saved_model_before_publication(auth_client, organization, provider):
    engine = organization[0]
    client = auth_client
    url, received = provider
    web_login(client, "operator@example.com")
    csrf = hidden(client.get("/ops/models/new"), "csrf")
    saved = client.post("/ops/models", data={**DATA, "csrf": csrf, "base_url": url})
    assert saved.status_code == 200 and not received
    with Session(engine) as db:
        model = db.scalar(select(PlatformModel).where(PlatformModel.code == DATA["code"]))
        path = f"/ops/models/{model.id}/test"
        assert not model.active
    assert client.post(path, data={"csrf": csrf, "revision": 0}).status_code == 409
    trial = client.post(path, data={"csrf": csrf, "revision": 1})
    assert trial.status_code == 200 and "运营试运行" in trial.text and ANSWER in trial.text
    assert "cloud/chat-v2.1" in trial.text and "chat456" in trial.text
    assert json.loads(received[0][2])["max_tokens"] == 16
    with Session(engine) as db:
        call = db.scalars(select(ModelCall)).one()
        assert call.is_test and call.usage["cached_tokens"] == 89 and call.usage["reasoning_tokens"] == 4
    web_login(client, "admin@example.com")
    assert client.post(path, data={"csrf": csrf, "revision": 1}).status_code == 403
    assert len(received) == 1


def test_bound_calls_are_audited_without_exposing_provider_secrets(auth_client, organization, provider, monkeypatch):
    engine, _, tenant, beta, sales, _, member = organization
    client = auth_client
    url, received = provider
    configure(client, engine, url)
    headers = signed_in(client, "employee@example.com")
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "enterprise", "tenant_id": str(tenant), "department_id": str(sales),
                  "membership_id": str(member)}, "request_id": str(uuid4()),
    }).json()["task_id"]
    path = f"/api/v1/tasks/{task}/chat/completions"
    catalog = client.get("/api/v1/models", headers=headers)
    assert DATA["code"] in catalog.json()["models"] and KEY not in catalog.text and url not in catalog.text
    assert "暂无调用记录" in client.get("/ops/calls").text

    def send(mode):
        return client.post(path, headers=headers, json={
            "model": DATA["code"], "stream": mode in ("stream", "cut"),
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": mode}],
            "tools": [{"type": "function", "function": {"name": "lookup"}}],
            "api_key": "ignored", "base_url": "ignored", "max_tokens": 900, "temperature": 1.2,
        })

    for mode, expected in [("chat", "success"), ("stream", "success"), ("cut", "interrupted"), ("error", "failed")]:
        result = send(mode)
        ref = UUID(result.headers["X-Request-ID"])
        route, key_ok, data, raw = received[-1]
        assert route == "/v1/chat/completions" and key_ok
        payload = json.loads(data)
        assert payload["model"] == DATA["upstream_model"] and payload["messages"][0]["content"] == PROMPT
        assert payload["temperature"] == 0.35 and payload["max_tokens"] == 600
        assert "enable_thinking" not in payload and "api_key" not in payload and "base_url" not in payload
        if mode == "stream":
            assert payload["stream_options"] == {"include_usage": True}
        if mode == "error":
            assert result.status_code == 502 and KEY not in result.text
        else:
            assert raw == result.content
        with Session(engine) as db:
            call = db.get(ModelCall, ref)
            assert call.state == expected and call.duration_ms >= call.first_byte_ms >= 0
            assert call.provider_request_id == "remote-id-5"
            assert call.response_bytes == len(raw) and call.http_status == (429 if mode == "error" else 200)
            assert PROMPT.encode() not in call.request_body and ANSWER.encode() not in call.response_body
            assert unseal(f"request:{ref}", call.request_body) == data
            assert unseal(f"response:{ref}", call.response_body) == raw.replace(KEY.encode(), b"[REDACTED]")
            if expected == "success":
                assert call.usage["total_tokens"] == 145 and call.finish_reason == "stop"
        details = client.get(f"/ops/calls/{ref}")
        assert details.status_code == 200 and KEY not in details.text and "<b>原文</b>" not in details.text
        assert PROMPT in unescape(details.text) and "销售部" in details.text
        if expected == "success":
            assert ANSWER in details.text and "145" in details.text

    usage = client.get(f"/api/v1/credits/calls?tenant_id={tenant}", headers=headers)
    assert usage.status_code == 200
    rows = usage.json()["items"]
    assert len(rows) == 4 and {row["task_id"] for row in rows} == {task}
    successful = [row for row in rows if row["state"] == "success"]
    assert len(successful) == 2
    assert all(row["usage"]["total_tokens"] == 145 for row in successful)
    assert {row["billing_state"] for row in rows} == {"unbilled"}
    assert all("messages" not in row and "response_body" not in row for row in rows)
    assert client.get("/api/v1/credits/calls", headers=headers).json()["items"] == []
    assert client.get(
        f"/api/v1/credits/calls?tenant_id={tenant}",
        headers=signed_in(client, "admin@example.com"),
    ).json()["items"] == []
    assert client.get(
        f"/api/v1/credits/calls?tenant_id={beta}", headers=headers
    ).status_code == 404

    def timeout(*_args):
        raise TimeoutError

    monkeypatch.setattr(inference, "upstream", timeout)
    result = send("timeout")
    assert result.status_code == 502
    assert "连接或读取超时" in client.get("/ops/calls/" + result.headers["X-Request-ID"]).text
    page = client.get("/ops/calls", params={"state": "failed", "q": task, "model": DATA["code"]})
    assert page.status_code == 200 and "429" in page.text and "remote-id-5" not in page.text
    assert PROMPT not in page.text and "调用详情" not in page.text
    assert "查看模型调用原文" in client.get("/ops/audit").text
    with Session(engine) as db:
        assert len(db.scalars(select(ModelCall)).all()) == 5
        assert all(KEY not in (e.reason or "") for e in db.scalars(select(AuditEvent)))
    for user in ("admin", "employee"):
        web_login(client, f"{user}@example.com")
        assert client.get("/ops/calls").status_code == 403
        assert client.get(f"/ops/calls/{ref}").status_code == 403


def test_connection_cancel_records_partial_response(auth_client, organization, provider):
    engine = organization[0]
    client = auth_client
    path, _ = configure(client, engine, provider[0])
    headers = signed_in(client, "employee@example.com")
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()["task_id"]
    ref = uuid4()
    with Session(engine) as db:
        model = db.get(PlatformModel, UUID(path.rsplit("/", 1)[1]))
        trace = Recorder(sessionmaker(engine), str(ref), UUID(task), model,
                         b'{"messages":[]}', True, KEY)
    trace.status = 200
    partial = b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
    result = BytesIO(partial)
    response = inference.AuditedStream(result, trace, "text/event-stream")

    async def send(event):
        if event["type"] == "http.response.body":
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, None, send))
    with Session(engine) as db:
        record = db.get(ModelCall, ref)
        assert record.state == "interrupted" and record.error == "客户端断开连接"
        assert result.closed and unseal(f"response:{ref}", record.response_body) == partial


def test_model_call_reserves_and_settles_personal_credits(auth_client, organization, provider, monkeypatch):
    engine, accounts, *_ = organization
    client = auth_client
    url, received = provider
    _, data = configure(client, engine, url)
    csrf = data["csrf"]
    with Session(engine) as db, db.begin():
        model = db.scalar(select(PlatformModel).where(PlatformModel.code == DATA["code"]))
        account = db.scalar(
            select(CreditAccount).where(
                CreditAccount.personal_workspace_id == accounts["employee"]["personal_workspace_id"]
            )
        )
        grant_credits(
            db,
            account.id,
            Decimal(100),
            source_type="test-model-billing",
            source_key="employee",
            idempotency_key="test-model-billing-employee",
        )
        model_id = model.id
    rate = {"csrf": csrf, "revision": "2", "input_points": "1", "output_points": "2"}
    assert client.post(f"/ops/models/{model_id}/rates", data=rate).status_code == 200
    headers = signed_in(client, "employee@example.com")
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()["task_id"]
    result = client.post(f"/api/v1/tasks/{task}/chat/completions", headers=headers, json={
        "model": DATA["code"], "messages": [{"role": "user", "content": "settle"}],
        "max_tokens": 900,
    })
    assert result.status_code == 200
    ref = UUID(result.headers["X-Request-ID"])
    with Session(engine) as db:
        call = db.get(ModelCall, ref)
        account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == accounts["employee"]["personal_workspace_id"]
        ))
        entries = db.scalars(select(CreditLedgerEntry).where(
            CreditLedgerEntry.account_id == account.id, CreditLedgerEntry.entry_type == "spend"
        )).all()
        assert call.billing_state == "settled" and call.charged_units == 2
        assert call.rate_revision == 3 and call.input_rate_units == 10000 and call.output_rate_units == 20000
        assert len(entries) == 1 and entries[0].amount_units == -2
        assert account.balance_units == 999998
    assert received[-1][1] is True

    failed = client.post(f"/api/v1/tasks/{task}/chat/completions", headers=headers, json={
        "model": DATA["code"], "messages": [{"role": "user", "content": "error"}],
    })
    assert failed.status_code == 502
    failed_ref = UUID(failed.headers["X-Request-ID"])
    with Session(engine) as db:
        failed_call = db.get(ModelCall, failed_ref)
        reservation = db.scalar(select(CreditReservation).where(CreditReservation.id == failed_call.reservation_id))
        account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == accounts["employee"]["personal_workspace_id"]
        ))
        assert failed_call.billing_state == "unknown" and failed_call.charged_units is None
        assert reservation.status == "unknown"
        assert account.balance_units == 999998

    web_login(client, "operator@example.com")
    reconciliation = client.get("/ops/reconciliation", params={"q": str(failed_ref)})
    assert reconciliation.status_code == 200
    assert str(failed_ref) in reconciliation.text and str(task) in reconciliation.text
    assert "用量待核对" in reconciliation.text and "预占" in reconciliation.text
    assert "remote-id-5" in client.get(
        "/ops/reconciliation", params={"q": "remote-id-5"}
    ).text
    assert PROMPT not in reconciliation.text and KEY not in reconciliation.text
    detail = client.get(f"/ops/calls/{failed_ref}")
    assert detail.status_code == 200 and "待核对的积分预占" in detail.text
    csrf = hidden(detail, "csrf")
    overage = client.post(f"/ops/calls/{failed_ref}/reconcile", data={
        "csrf": csrf, "input_tokens": "10000000", "output_tokens": "0",
    }, follow_redirects=False)
    assert overage.status_code == 409 and "实际用量超过预占额度，当前没有补扣" in overage.text
    with Session(engine) as db:
        failed_call = db.get(ModelCall, failed_ref)
        reservation = db.get(CreditReservation, failed_call.reservation_id)
        assert failed_call.billing_state == "unknown" and reservation.status == "unknown"
    preview = client.post(f"/ops/calls/{failed_ref}/preview", data={
        "csrf": csrf, "input_tokens": "130", "output_tokens": "15",
    })
    assert preview.status_code == 200 and "结算后释放" in preview.text and "锁定费率 v3" in preview.text
    assert hidden(preview, "confirmed_units") == "2"
    reconciled = client.post(f"/ops/calls/{failed_ref}/reconcile", data={
        "csrf": csrf, "input_tokens": "130", "output_tokens": "15", "confirmed_units": hidden(preview, "confirmed_units"),
    }, follow_redirects=False)
    assert reconciled.status_code == 303, reconciled.text
    with Session(engine) as db:
        failed_call = db.get(ModelCall, failed_ref)
        reservation = db.scalar(select(CreditReservation).where(CreditReservation.id == failed_call.reservation_id))
        assert failed_call.billing_state == "settled" and failed_call.charged_units == 2
        assert reservation.status == "settled"
    assert client.post(f"/ops/calls/{failed_ref}/reconcile", data={
        "csrf": csrf, "input_tokens": "130", "output_tokens": "15",
    }, follow_redirects=False).status_code == 409

    cannot_release_success = client.post(f"/ops/calls/{ref}/release", data={
        "csrf": csrf, "confirmed_not_sent": "yes",
    }, follow_redirects=False)
    assert cannot_release_success.status_code == 409

    upstream_before_timeout = inference.upstream

    def timeout_before_send(*_args):
        raise TimeoutError

    monkeypatch.setattr(inference, "upstream", timeout_before_send)
    not_sent = client.post(f"/api/v1/tasks/{task}/chat/completions", headers=headers, json={
        "model": DATA["code"], "messages": [{"role": "user", "content": "not-sent"}],
    })
    assert not_sent.status_code == 502
    not_sent_ref = UUID(not_sent.headers["X-Request-ID"])
    with Session(engine) as db:
        not_sent_call = db.get(ModelCall, not_sent_ref)
        not_sent_reservation = db.get(CreditReservation, not_sent_call.reservation_id)
        assert not_sent_call.billing_state == "unknown" and not_sent_reservation.status == "unknown"
    detail = client.get(f"/ops/calls/{not_sent_ref}")
    csrf = hidden(detail, "csrf")
    released = client.post(f"/ops/calls/{not_sent_ref}/release", data={
        "csrf": csrf, "confirmed_not_sent": "yes",
    }, follow_redirects=False)
    assert released.status_code == 303
    with Session(engine) as db:
        not_sent_call = db.get(ModelCall, not_sent_ref)
        not_sent_reservation = db.get(CreditReservation, not_sent_call.reservation_id)
        account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == accounts["employee"]["personal_workspace_id"]
        ))
        assert not_sent_call.billing_state == "released" and not_sent_call.charged_units == 0
        assert not_sent_reservation.status == "released" and account.balance_units == 999996
    monkeypatch.setattr(inference, "upstream", upstream_before_timeout)

    tenant_id = organization[2]
    membership_id = organization[6]
    department_id = organization[4]
    with Session(engine) as db, db.begin():
        enterprise_account = db.scalar(select(CreditAccount).where(CreditAccount.tenant_id == tenant_id))
        grant_credits(
            db,
            enterprise_account.id,
            Decimal(20),
            source_type="test-model-billing",
            source_key="enterprise",
            idempotency_key="test-model-billing-enterprise",
        )
    enterprise_task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "enterprise", "tenant_id": str(tenant_id),
                  "membership_id": str(membership_id), "department_id": str(department_id)},
        "request_id": str(uuid4()),
    }).json()["task_id"]
    before = len(received)
    enterprise_result = client.post(f"/api/v1/tasks/{enterprise_task}/chat/completions", headers=headers, json={
        "model": DATA["code"], "messages": [{"role": "user", "content": "enterprise"}],
        "max_tokens": 900,
    })
    assert enterprise_result.status_code == 200 and len(received) == before + 1
    enterprise_ref = UUID(enterprise_result.headers["X-Request-ID"])
    with Session(engine) as db:
        enterprise_call = db.get(ModelCall, enterprise_ref)
        enterprise_account = db.scalar(select(CreditAccount).where(CreditAccount.tenant_id == tenant_id))
        personal_account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == accounts["employee"]["personal_workspace_id"]
        ))
        enterprise_spend = db.scalars(select(CreditLedgerEntry).where(
            CreditLedgerEntry.account_id == enterprise_account.id, CreditLedgerEntry.entry_type == "spend"
        )).all()
        assert enterprise_call.billing_state == "settled" and enterprise_call.charged_units == 2
        assert len(enterprise_spend) == 1 and enterprise_spend[0].amount_units == -2
        assert enterprise_account.balance_units == 199998
        assert personal_account.balance_units == 999996

    other_headers = signed_in(client, "other@example.com")
    other_task = client.post("/api/v1/tasks", headers=other_headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()["task_id"]
    before = len(received)
    denied = client.post(f"/api/v1/tasks/{other_task}/chat/completions", headers=other_headers, json={
        "model": DATA["code"], "messages": [{"role": "user", "content": "no credits"}],
    })
    assert denied.status_code == 402 and len(received) == before
    denied_ref = UUID(denied.headers["X-Request-ID"])
    with Session(engine) as db:
        denied_call = db.get(ModelCall, denied_ref)
        assert denied_call.state == "failed" and denied_call.billing_state == "denied"
        assert "个人可用积分不足" in denied_call.error


def test_parallel_tasks_keep_their_payer_through_failure_and_revocation(
    auth_client, organization, provider, monkeypatch
):
    engine, accounts, tenant, _, sales, finance, member = organization
    client = auth_client
    url, received = provider
    path, form = configure(client, engine, url)
    assert client.post(f"{path}/rates", data={
        "csrf": form["csrf"], "revision": "2", "input_points": "1", "output_points": "2",
    }).status_code == 200
    headers = signed_in(client, "employee@example.com")

    def task(space):
        response = client.post("/api/v1/tasks", headers=headers, json={
            "space": space, "request_id": str(uuid4()),
        })
        assert response.status_code == 200
        return response.json()["task_id"]

    def invoke(task_id, content):
        return client.post(f"/api/v1/tasks/{task_id}/chat/completions", headers=headers, json={
            "model": DATA["code"], "messages": [{"role": "user", "content": content}],
        })

    def fund(condition, label):
        with Session(engine) as db, db.begin():
            account = db.scalars(select(CreditAccount).where(condition)).one()
            grant_credits(db, account.id, Decimal(10), source_type="test",
                          source_key=label, idempotency_key=label)
            return account.id

    scope = {"kind": "enterprise", "tenant_id": str(tenant), "membership_id": str(member)}
    work = task({**scope, "department_id": str(sales)})
    private = task({"kind": "personal"})
    personal = fund(CreditAccount.personal_workspace_id == UUID(accounts["employee"]["personal_workspace_id"]), "personal")
    empty = invoke(work, "unfunded")
    assert empty.status_code == 402 and empty.json()["error"]["code"] == "insufficient_enterprise_credits"
    assert received == []
    pool = fund(CreditAccount.tenant_id == tenant, "enterprise")

    # Both calls must hold a reservation before either can finish.
    barrier = Barrier(2)
    upstream = inference.upstream

    def overlap(*args):
        barrier.wait(timeout=10)
        return upstream(*args)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as threads:
        patch.setattr(inference, "upstream", overlap)
        results = list(threads.map(invoke, (work, private), ("enterprise", "personal")))
    assert [result.status_code for result in results] == [200, 200]
    with Session(engine) as db:
        for result, task_id, payer in zip(results, (work, private), (pool, personal), strict=True):
            call = db.get_one(ModelCall, UUID(result.headers["X-Request-ID"]))
            entry = db.scalars(select(CreditLedgerEntry).where(
                CreditLedgerEntry.reservation_id == call.reservation_id
            )).one()
            assert str(call.task_id) == task_id
            assert entry.account_id == payer and entry.amount_units == -call.charged_units == -2

    failed = invoke(work, "error")
    assert failed.status_code == 502 and len(received) == 3
    with Session(engine) as db, db.begin():
        call = db.get_one(ModelCall, UUID(failed.headers["X-Request-ID"]))
        assert call.billing_state == "unknown"
        assert db.get_one(CreditReservation, call.reservation_id).account_id == pool
        set_quota_policy(db, tenant, UUID(accounts["admin"]["id"]), QuotaPolicyChange(
            scope_type="department", department_id=sales, monthly_limit_units=0, expected_revision=0,
        ), "sales-limit")
    denied = invoke(work, "over budget")
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "quota_exceeded"
    assert denied.headers["X-Quota-Scope"] == "department"
    items = client.get(f"/api/v1/credits/calls?tenant_id={tenant}", headers=headers).json()["items"]
    assert items[0]["billing_state"] == "denied" and "部门" in items[0]["error"]
    assert {item["task_id"] for item in items} == {work}
    with Session(engine) as db, db.begin():
        db.delete(db.get_one(MemberDepartment, (tenant, member, sales)))
        db.add(MemberDepartment(tenant_id=tenant, membership_id=member, department_id=finance))
    assert invoke(work, "transferred").status_code == 403
    moved = task({**scope, "department_id": str(finance)})
    assert client.post(f"/api/v1/tenants/{tenant}/memberships/me/leave", headers=headers).status_code == 200
    assert invoke(moved, "left").status_code == 403
    assert client.get(f"/api/v1/models?task_id={moved}", headers=headers).status_code == 403
    assert client.get(f"/api/v1/credits/calls?tenant_id={tenant}", headers=headers).status_code == 404
    assert len(received) == 3
    with Session(engine) as db:
        assert db.get_one(CreditAccount, pool).balance_units == 99_998
        assert db.get_one(CreditAccount, personal).balance_units == 99_998
    assert invoke(private, "still personal").status_code == 200
    items = client.get("/api/v1/credits/calls", headers=headers).json()["items"]
    assert [item["task_id"] for item in items] == [private, private]
