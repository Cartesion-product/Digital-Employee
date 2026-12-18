"""Opt-in real Electron + Gateway acceptance. All model traffic stays on loopback."""

import json
import os
import socket
import subprocess
from decimal import Decimal
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import sleep
from uuid import UUID, uuid4

import pytest
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.credits import grant_credits
from saas_api.credits_models import CreditAccount, CreditLedgerEntry
from saas_api.model_calls import ModelCall
from saas_api.order_models import PurchaseOrder
from saas_api.organizations.models import Membership
from saas_api.task_models import TaskOwner
from test_auth import credentials
from test_fulfillment import _product
from test_model_calls import DATA, configure

ROOT = Path(__file__).resolve().parents[3]
AGENT = os.getenv("SAAS_AGENT_PYTHON")
ELECTRON = os.getenv("SAAS_TEST_ELECTRON")
STOP_TEST_GATEWAY = """
from pathlib import Path
from gateway.status import get_running_pid_identity_strict
from hermes_cli.gateway import stop_profile_gateway
from hermes_constants import get_hermes_home
from time import monotonic, sleep
import sys
home = Path(sys.argv[1]).resolve()
assert get_hermes_home().resolve() == home
identity = get_running_pid_identity_strict(home / "gateway.pid")
deadline = monotonic() + 30
while identity is None and monotonic() < deadline:
    sleep(0.5)
    identity = get_running_pid_identity_strict(home / "gateway.pid")
if identity:
    stop_profile_gateway(expected_pid=identity[0])
    assert get_running_pid_identity_strict(home / "gateway.pid") is None
"""


def local_model(probes):
    class LocalModel(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = payload["messages"]
            tools = {item["function"]["name"] for item in payload.get("tools", [])}
            tool_results = [msg["content"] for msg in messages if msg["role"] == "tool"]
            probe = next((p for p in probes if str(p) in str(messages[-1]["content"])), None)
            usage = {"prompt_tokens": 130, "completion_tokens": 15, "total_tokens": 145}
            response = {"id": uuid4().hex, "model": DATA["upstream_model"], "usage": usage}
            finish = "stop"
            message = {"role": "assistant", "content": "验收对话"}
            if "read_file" in tools and probe and not tool_results:
                finish = "tool_calls"
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_" + uuid4().hex, "index": 0, "type": "function",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": str(probe)})},
                }]}
            elif tool_results:
                # A tool error is also a tool response. Reply only after the actual random marker comes back.
                marker = next((p.stem for p, value in probes.items() if value in str(tool_results[-1])), "missing")
                message["content"] = f"读取完成 {marker}"

            stream = payload.get("stream")
            response["choices"] = [{"index": 0, "delta" if stream else "message": message, "finish_reason": finish}]
            data = json.dumps(response, ensure_ascii=False).encode()
            if stream:
                data = b"data: " + data + b"\n\ndata: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return LocalModel


def run_desktop(tmp_path, origin, account, tokens, department, script="scripts/test-saas-billing.mjs"):
    assert AGENT and ELECTRON
    key = sha256(json.dumps([origin, account["id"], account["personal_workspace_id"]], separators=(",", ":")).encode())
    data = tmp_path / "user-data"
    scope = data / "saas-workspaces" / key.hexdigest()
    scope.mkdir(parents=True)
    (data / "saas-active-workspace").write_text(key.hexdigest(), encoding="utf-8")
    (scope / "keep-separate").write_text("1", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "COMSPEC",
        "PATHEXT", "SYSTEMDRIVE", "WINDIR", "LANG", "HERMES_GIT_BASH_PATH", "PROGRAMFILES", "PROGRAMFILES(X86)",
    }}
    env.update(HOME=str(tmp_path), HERMES_DESKTOP_PYTHON=AGENT, SAAS_TEST_ELECTRON=ELECTRON)
    fixture = {"origin": origin, "tokens": tokens, "account": account, "data": str(data), "department": str(department)}
    try:
        result = subprocess.run(
            ["node", script], cwd=ROOT / "apps/desktop", env=env,
            input=json.dumps(fixture), capture_output=True, encoding="utf-8", timeout=600, check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr[-3500:]
        return json.loads(result.stdout)
    finally:
        home = scope / "hermes-home"
        if home.is_dir():
            subprocess.run(
                [AGENT, "-c", STOP_TEST_GATEWAY, str(home)], cwd=ROOT, timeout=90, check=True,
                env={**env, "HERMES_HOME": str(home)},
            )


@pytest.mark.skipif(not AGENT or not ELECTRON, reason="Set SAAS_AGENT_PYTHON and SAAS_TEST_ELECTRON for desktop acceptance")
def test_desktop_tool_calls_match_each_payers_ledger(auth_client, organization, monkeypatch, tmp_path):
    engine, accounts, tenant, _, sales, _, _ = organization
    account = accounts["admin"]
    workspace = UUID(account["personal_workspace_id"])
    probes = {tmp_path / f"{kind}.txt": uuid4().hex for kind in ("enterprise", "personal")}
    for file, value in probes.items():
        file.write_text(value, encoding="utf-8")

    with socket.socket() as sock, ThreadingHTTPServer(("127.0.0.1", 0), local_model(probes)) as provider:
        url = f"http://127.0.0.1:{provider.server_port}/v1"
        monkeypatch.setenv("SAAS_MODEL_LOCAL_ORIGINS", url)
        monkeypatch.setenv("SAAS_TEST_PAYMENT_KEY", uuid4().hex + uuid4().hex)
        monkeypatch.setenv("SAAS_TEST_PAYMENT_MODE", "1")
        monkeypatch.setenv("SAAS_FULFILLMENT_WORKER", "1")
        _product(engine, accounts)
        path, form = configure(auth_client, engine, url)
        for revision, action in [(2, {"action": "default"}), (3, {"input_points": "1", "output_points": "2"})]:
            target = path if revision == 2 else path + "/rates"
            response = auth_client.post(target, data={"csrf": form["csrf"], "revision": revision, **action})
            assert response.status_code == 200
        with Session(engine) as db, db.begin():
            payers = {
                "enterprise": db.scalars(select(CreditAccount.id).where(CreditAccount.tenant_id == tenant)).one(),
                "personal": db.scalars(select(CreditAccount.id).where(CreditAccount.personal_workspace_id == workspace)).one(),
            }
            for kind, payer in payers.items():
                grant_credits(db, payer, Decimal(100), source_type="test", source_key=kind, idempotency_key=kind)

        login = auth_client.post("/auth/login", json=credentials(account["email"]))
        assert login.status_code == 200
        sock.bind(("127.0.0.1", 0))
        api = uvicorn.Server(uvicorn.Config(auth_client.app, log_level="error", access_log=False))
        api_thread = Thread(target=api.run, kwargs={"sockets": [sock]}, daemon=True)
        api_thread.start()
        model_thread = Thread(target=provider.serve_forever, daemon=True)
        model_thread.start()
        try:
            for _ in range(100):
                if api.started:
                    break
                sleep(.1)
            assert api.started
            shown = run_desktop(tmp_path, f"http://127.0.0.1:{sock.getsockname()[1]}", account, login.json(), sales)
        finally:
            api.should_exit = True
            api_thread.join(timeout=10)
            provider.shutdown()
            model_thread.join(timeout=10)

    with Session(engine) as db:
        owners = db.scalars(select(TaskOwner).where(TaskOwner.user_id == UUID(account["id"]))).all()
        assert len(owners) == 2
        for kind, payer in payers.items():
            if kind == "enterprise":
                owner, = [item for item in owners if item.tenant_id == tenant]
                admin_membership = db.scalar(select(Membership.id).where(
                    Membership.tenant_id == tenant, Membership.user_id == UUID(account["id"]),
                ))
                assert (owner.membership_id, owner.department_id) == (admin_membership, sales)
            else:
                owner, = [item for item in owners if item.personal_workspace_id == workspace]
            calls = db.scalars(select(ModelCall).where(ModelCall.task_id == owner.id)).all()
            spends = db.scalars(select(CreditLedgerEntry).where(
                CreditLedgerEntry.account_id == payer, CreditLedgerEntry.entry_type == "spend",
            )).all()
            assert len(spends) == len(calls) >= 2
            assert all(c.state == "success" and c.billing_state == "settled" and c.code == DATA["code"] for c in calls)
            assert all(c.charged_units == 2 and c.usage["total_tokens"] == 145 for c in calls)
            assert {s.reservation_id: -s.amount_units for s in spends} == {c.reservation_id: c.charged_units for c in calls}
            assert db.get_one(CreditAccount, payer).balance_units == 1_000_000 + 1_107_500 - 2 * len(calls)
            assert shown[kind] == {"task": str(owner.id)[:8], "count": len(calls)}
            print(kind, len(calls), "calls,", len(calls) * 145, "tokens,", len(calls) * 2, "credit units")
        purchases = db.scalars(select(PurchaseOrder).where(PurchaseOrder.buyer_id == UUID(account["id"]))).all()
        assert len(purchases) == 2
        assert {(item.tenant_id, item.account_id) for item in purchases} == {
            (tenant, payers["enterprise"]), (None, payers["personal"]),
        }
        assert all(item.payment_status == "paid" and item.fulfillment_status == "issued" for item in purchases)
        grants = db.scalars(select(CreditLedgerEntry).where(
            CreditLedgerEntry.account_id.in_(payers.values()), CreditLedgerEntry.entry_type == "grant",
            CreditLedgerEntry.source_type.in_(("purchase_package", "purchase_gift")),
        )).all()
        assert len(grants) == 4
        assert {item.source_key for item in grants} == {str(item.id) for item in purchases}
        assert all(sum(item.amount_units for item in grants if item.source_key == str(order.id)) == 1_107_500
                   for order in purchases)
