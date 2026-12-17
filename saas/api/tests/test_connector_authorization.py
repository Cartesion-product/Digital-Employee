"""Real HTTP customer-system fixture shared by API and desktop acceptance tests."""

import json
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.organizations.models import AuditEvent, Tenant
from saas_api.organizations.resource_models import ConnectorGrant
from test_auth import credentials
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in
from test_resources import MCP, create

FOLLOW = "customer.followup"
READ = "customer.read"
TOKEN = "fixture-only-bearer"


@pytest.fixture
def crm(monkeypatch):
    state = SimpleNamespace(calls=[], mode="ok", response_format="json", on_call=None)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self):
            assert self.path == "/mcp"
            assert self.headers["Authorization"] == "Bearer " + TOKEN
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = body["method"]
            if method == "initialize":
                result = {"protocolVersion": body["params"]["protocolVersion"], "capabilities": {"tools": {}}}
            elif method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            elif method == "tools/list":
                schema = {"type": "object", "properties": {"note": {"type": "string"}}, "required": ["note"]}
                result = {"tools": [{"name": t, "description": "记录客户跟进", "inputSchema": schema}
                                    for t in (FOLLOW, READ, "internal")]}
            else:
                assert method == "tools/call" and self.headers["Mcp-Session-Id"] == "customer-session"
                state.calls.append(body["params"])
                if state.on_call:
                    state.on_call()
                if state.mode == "deny":
                    self.send_response(401)
                    self.end_headers()
                    return
                result = {"content": [{"type": "text", "text": "已记录跟进"}]}
                if state.mode == "error":
                    result["isError"] = True
                if state.mode == "echo":
                    result["content"][0]["text"] = TOKEN
            data = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode()
            self.send_response(200)
            content = "application/json"
            if state.response_format == "sse":
                content = "text/event-stream"
                lines = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}, indent=1).splitlines()
                data = b": connected\r\n\r\n" + b"".join(
                    ("data: " + line + "\r\n").encode() for line in lines
                ) + b"\r\n"
            self.send_header("Content-Type", content)
            self.send_header("Mcp-Session-Id", "customer-session")
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}/mcp"
        monkeypatch.setenv("SAAS_MCP_URLS", state.url)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


def publish(client, api, admin, connector, sales, tool):
    agent = create(client, admin, api + "/agents", {
        "name": "客户助手 " + tool, "role": "销售助理", "steps": "整理跟进记录",
        "departments": [str(sales)], "tools": [{"version_id": connector["version_id"], "tool": tool}],
    })
    release = client.post(
        api + f"/agents/{agent['id']}/releases",
        headers={**admin, "Idempotency-Key": str(uuid4())},
        json={"revision": 1, "version": 1, "changes": "销售部试用"},
    )
    assert release.status_code == 201, release.text
    return release.json()["id"]


def setup_connector(client, organization, crm, *, mode="employee"):
    engine, _, tenant, _, sales, _, member = organization
    admin = signed_in(client, "admin@example.com")
    employee = signed_in(client, "employee@example.com")
    api = f"/api/v1/tenants/{tenant}"
    definition = {**MCP, "authorization": mode, "url": crm.url, "tools": [FOLLOW, READ]}
    connector = create(client, admin, api + "/connectors", definition)
    release = publish(client, api, admin, connector, sales, FOLLOW)
    return SimpleNamespace(
        client=client, employee=employee, admin=admin, api=api, engine=engine, definition=definition,
        connector=connector, endpoint=api + "/connectors/" + connector["id"],
        scope={"membership_id": str(member), "department_id": str(sales), "release_id": release},
        grant={"credential": TOKEN, "version_id": connector["version_id"]},
    )


def post(ctx, action="authorize", body=None):
    return ctx.client.post(ctx.endpoint + "/" + action, params=ctx.scope, headers=ctx.employee, json=body or ctx.grant)


def status(ctx):
    return ctx.client.get(ctx.endpoint + "/status", headers=ctx.employee, params=ctx.scope)


def rpc(ctx, method="tools/call", tool=FOLLOW, data=None):
    body = {"jsonrpc": "2.0", "method": method}
    if method == "tools/call":
        body["params"] = data if data is not None else {
            "name": tool, "arguments": {"note": "约定周一回访"}
        }
    if not method.startswith("notifications/"):
        body["id"] = 1
    return post(ctx, "mcp", body)


def test_scoped_http_mcp_and_upstream_rejection(auth_client, organization, crm, monkeypatch):
    ctx = setup_connector(auth_client, organization, crm)
    assert status(ctx).json()["state"] == "required"
    assert rpc(ctx, "initialize").status_code == 403
    assert post(ctx, body={**ctx.grant, "credential": "bad\r\nvalue"}).status_code == 422
    assert post(ctx).json()["authorized"]
    assert rpc(ctx, "initialize").json()["result"]["capabilities"]["tools"]
    notified = rpc(ctx, "notifications/initialized")
    assert notified.status_code == 202 and not notified.content
    assert rpc(ctx, "ping").status_code == 200
    tools = rpc(ctx, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == [FOLLOW] and tools[0]["inputSchema"]["required"] == ["note"]
    assert rpc(ctx).json()["result"]["content"][0]["text"] == "已记录跟进"
    crm.response_format = "sse"
    assert rpc(ctx, "tools/list").json()["result"]["tools"][0]["name"] == FOLLOW
    assert rpc(ctx).json()["result"]["content"][0]["text"] == "已记录跟进"
    crm.response_format = "json"
    assert rpc(ctx, "tools/call", data="x" * (2 * 1024 * 1024)).status_code == 422
    other = publish(auth_client, ctx.api, ctx.admin, ctx.connector, organization[4], READ)
    assert rpc(ctx, tool=READ).status_code == 403
    first = ctx.scope["release_id"]
    ctx.scope["release_id"] = other
    assert rpc(ctx).status_code == 403
    ctx.scope["release_id"] = first
    with monkeypatch.context() as settings:
        settings.delenv("SAAS_MCP_URLS")
        assert rpc(ctx).status_code == 403
    assert len(crm.calls) == 2
    for mode in ("error", "echo"):
        crm.mode = mode
        failed = rpc(ctx)
        assert failed.status_code == 502 and TOKEN not in failed.text
    crm.mode = "deny"
    crm.on_call = lambda: post(ctx)
    assert rpc(ctx).status_code == 403
    assert status(ctx).json()["authorized"]
    crm.on_call = None
    assert rpc(ctx).status_code == 403
    assert status(ctx).json()["state"] == "revoked"
    assert post(ctx).json()["authorized"]
    assert post(ctx, "revoke").json()["state"] == "revoked"
    assert rpc(ctx).status_code == 403
    with Session(ctx.engine) as db:
        grant = db.scalar(select(ConnectorGrant))
        assert grant.state == "revoked" and grant.token_ciphertext is None
        events = db.scalars(select(AuditEvent)).all()
        actions = {event.action for event in events}
        assert {"connector.revoked", "connector.denied", "connector.failed", "connector.called",
                "connector.tools_listed"} <= actions
        assert any(event.reason and " ms" in event.reason for event in events if event.action == "connector.called")


@pytest.mark.parametrize("event", ["transfer", "leave", "remove", "suspend", "withdraw"])
def test_online_revocation_blocks_previous_session_and_release(auth_client, organization, crm, event):
    client = auth_client
    ctx = setup_connector(client, organization, crm)
    engine, _, tenant, _, _, finance, member = organization
    assert post(ctx).json()["authorized"]
    assert rpc(ctx).status_code == 200
    path = ctx.api + "/releases/" + ctx.scope["release_id"]
    if event == "leave":
        assert client.post(ctx.api + "/memberships/me/leave", headers=ctx.employee).status_code == 200
    elif event == "withdraw":
        assert client.post(path + "/withdraw", headers=ctx.admin).status_code == 200
    elif event == "suspend":
        with Session(engine) as db, db.begin():
            db.get(Tenant, tenant).status = "suspended"
    else:
        body = {"department_ids": [str(finance)]} if event == "transfer" else {"status": "removed"}
        assert client.patch(ctx.api + f"/members/{member}", headers=ctx.admin, json=body).status_code == 200
    assert rpc(ctx).status_code in (403, 404) and len(crm.calls) == 1
    assert status(ctx).status_code in (403, 404)
    assert client.get(path + "/download", headers=ctx.employee).status_code in (403, 404)
    catalog = client.get(ctx.api + "/catalog", headers=ctx.employee)
    assert catalog.status_code in (403, 404) or catalog.json()["items"] == []
    assert client.get("/api/v1/context", headers=ctx.employee).status_code == 200
    if event in ("transfer", "leave", "remove"):
        with Session(engine) as db:
            assert db.scalar(select(ConnectorGrant)).token_ciphertext is None


def test_proxy_web_configuration_and_rotation(auth_client, organization, crm):
    ctx = setup_connector(auth_client, organization, crm, mode="proxy")
    assert status(ctx).json()["state"] == "unavailable"
    payload = {"credential": TOKEN, "revision": 1}
    assert auth_client.post(ctx.endpoint + "/proxy", json=payload, headers=ctx.employee).status_code == 403
    web_login(auth_client, "admin@example.com")
    page = ctx.endpoint.replace("/api/v1/tenants", "/enterprise")
    detail = auth_client.get(page)
    assert "配置企业代理凭据" in detail.text
    saved = auth_client.post(page + "/proxy", data={**payload, "csrf": hidden(detail, "csrf")})
    assert "更新企业代理凭据" in saved.text and TOKEN not in saved.text
    assert rpc(ctx).status_code == 200
    crm.mode = "deny"
    assert rpc(ctx).status_code == 403
    assert status(ctx).json()["state"] == "unavailable"
    assert auth_client.post(ctx.endpoint + "/proxy", json=payload, headers=ctx.admin).status_code == 200
    assert status(ctx).json()["authorized"]
    assert post(ctx, "revoke").status_code == 403
    with Session(ctx.engine) as db:
        assert db.scalar(select(ConnectorGrant)) is None


def test_expiry_revision_and_other_tenant(auth_client, organization, crm):
    ctx = setup_connector(auth_client, organization, crm)
    assert post(ctx).json()["authorized"]
    with Session(ctx.engine) as db, db.begin():
        db.scalar(select(ConnectorGrant)).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert status(ctx).json()["state"] == "expired"
    assert rpc(ctx).status_code == 403
    assert post(ctx).json()["authorized"]
    updated = auth_client.patch(ctx.endpoint, headers={**ctx.admin, "Idempotency-Key": "connector-v2"}, json={
        "revision": 1, "definition": {**ctx.definition, "name": "客户系统新版"},
    })
    assert updated.status_code == 200
    assert status(ctx).json()["state"] == "expired"
    assert post(ctx).status_code == 409
    assert post(ctx, body={**ctx.grant, "version_id": updated.json()["version_id"]}).json()["authorized"]
    other = signed_in(auth_client, "other@example.com")
    assert auth_client.get(ctx.endpoint + "/status", params=ctx.scope, headers=other).status_code == 404
    assert auth_client.get(ctx.endpoint + "/status", headers=ctx.employee).status_code == 422
    ctx.scope["membership_id"] = str(uuid4())
    assert rpc(ctx).status_code == 404


def test_login_resume_employee_authorization_and_stale_form(auth_client, organization, crm):
    ctx = setup_connector(auth_client, organization, crm)
    route = status(ctx).json()["authorization_url"]
    login = auth_client.get(route + "&done=1")
    assert "授权已完成" not in login.text
    page = auth_client.post("/account/login", data={
        **credentials("employee@example.com"), "csrf": hidden(login, "csrf"), "next": hidden(login, "next"),
    })
    assert "不会写入企业助手 Profile" in page.text and "平台运营" not in page.text
    fields = {k: hidden(page, k) for k in ("csrf", "revision", "version_id", *ctx.scope)}
    target = route.partition("?")[0]
    assert auth_client.post(target, data={**fields, "version_id": str(uuid4()), "credential": TOKEN}).status_code == 409
    done = auth_client.post(target, data={**fields, "credential": TOKEN})
    assert done.status_code == 200 and "授权已完成" in done.text and TOKEN not in done.text
    assert status(ctx).json()["authorized"]
