import asyncio
import json
from html import unescape
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from saas_api import inference
from saas_api.catalog import PlatformModel
from saas_api.model_calls import ModelCall, Recorder
from saas_api.organizations.models import AuditEvent
from saas_api.vault import unseal
from test_auth import auth_client
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in
from test_organizations import organization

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
    engine, _, tenant, _, sales, _, member = organization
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
