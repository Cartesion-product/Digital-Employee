"""Optional cross-runtime acceptance test with a local, deterministic model and CRM."""

import json
import os
import re
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from test_connector_authorization import crm, post, setup_connector

ROOT = Path(__file__).resolve().parents[3]
AGENT = os.getenv("SAAS_AGENT_PYTHON")
DRIVER = """
import sys
from tools.mcp.manager import discover_mcp_tools, shutdown_all_managers
from tools.mcp.enterprise import managed_servers
from run_agent import AIAgent

try:
    servers = list(managed_servers())
    names = discover_mcp_tools()
    assert len(servers) == 1 and any('followup' in name for name in names), (servers, names)
    agent = AIAgent(base_url=sys.argv[1], api_key='local-fixture', provider='custom', api_mode='chat_completions', model='fixture',
                    enabled_toolsets=servers, quiet_mode=True, max_iterations=4,
                    skip_memory=True, skip_background_review=True, skip_context_files=True)
    agent._disable_streaming = True
    result = agent.run_conversation(user_message='为测试客户记录周一回访，然后再次尝试。')
    assert '验收结束' in str(result.get('final_response')), (result.get('failure_reason'),str(result.get('error'))[:500])
finally:
    shutdown_all_managers()
"""


@pytest.mark.skipif(not AGENT, reason="Set SAAS_AGENT_PYTHON to the desktop Agent interpreter for cross-runtime acceptance")
def test_desktop_agent_and_open_connection_after_removal(auth_client, organization, crm, tmp_path):  # health: allow F811 -- pytest injects the imported fixtures by parameter name
    assert AGENT is not None
    ctx = setup_connector(auth_client, organization, crm)
    assert post(ctx).json()["authorized"]
    _, accounts, tenant, _, sales, _, member = organization
    outcomes = []

    class Model(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "messages" not in body:
                self.send_error(404)
                return
            results = [item for item in body["messages"] if item["role"] == "tool"]
            if results and len(results) > 1:
                outcomes.append(results[-1]["content"])
                if len(outcomes) == 1:
                    changed = auth_client.patch(ctx.api + f"/members/{member}", headers=ctx.admin, json={"status": "removed"})
                    assert changed.status_code == 200
            msg = {"role": "assistant", "content": "验收结束"}
            if len(outcomes) < 2:
                name, args = "tool_search", {"queries": ["customer followup"]}
                if results:
                    match = re.search(r"mcp__zeroth_[a-z0-9]+__customer_followup", str(results[0]))
                    assert match, str(results[0])[:350]
                    name = "tool_call"
                    args = {"calls": [{"name": match[0] if match else "missing", "arguments": {"note": "约定周一回访"}}]}
                msg.update(content=None, tool_calls=[{
                    "id": f"crm_{len(results)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }])
            payload = {"id": "local", "object": "chat.completion", "created": 1, "model": "fixture",
                       "choices": [{"index": 0, "message": msg,
                                    "finish_reason": "tool_calls" if "tool_calls" in msg else "stop"}],
                       "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

    with socket.socket() as sock, ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(auth_client.app, lifespan="off", log_level="error")
        server = uvicorn.Server(config)

        def serve_api():
            server.run(sockets=[sock])  # ty: ignore[no-matching-overload] -- uvicorn supports bound listening sockets at runtime

        api_thread = threading.Thread(target=serve_api, daemon=True)
        api_thread.start()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP", "COMSPEC",
            "PATHEXT", "SYSTEMDRIVE", "WINDIR", "LANG",
        }}
        desktop = subprocess.Popen(["node", "--import", "tsx", "scripts/test-saas-connector.ts"],
                                   cwd=ROOT / "apps/desktop", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   env=env, text=True, encoding="utf-8")
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.05)
            assert server.started
            assert desktop.stdin and desktop.stdout
            scope = {"hermesHome": str(tmp_path), "prefix": "saas-tenant-" + "a" * 20 + "-",
                     "user_id": accounts["employee"]["id"], "tenant_id": str(tenant),
                     "membership_id": str(member), "department_id": str(sales)}
            desktop.stdin.write(json.dumps({
                "scope": scope, "origin": f"http://127.0.0.1:{sock.getsockname()[1]}",
                "authorization": ctx.employee["Authorization"], "release": ctx.scope["release_id"],
            }) + "\n")
            desktop.stdin.flush()
            profile = desktop.stdout.readline().strip()
            assert profile.startswith(scope["prefix"])
            home = tmp_path / "profiles" / profile
            env.update(HERMES_HOME=str(home), HERMES_RUNTIME_DIR=str(tmp_path / "runtime"),
                       HERMES_SAAS_MODEL_BRIDGE=str(tmp_path / "saas-model.json"), PYTHONUTF8="1",
                       PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1,localhost")
            run = subprocess.run([AGENT, "-c", DRIVER, f"http://127.0.0.1:{model.server_port}/v1"], cwd=ROOT,
                                 env=env, capture_output=True, text=True, encoding="utf-8", timeout=100, check=False)
            assert run.returncode == 0, run.stderr[-1500:]
            assert len(outcomes) == 2, (len(outcomes), run.stderr[-500:])
            assert "已记录跟进" in str(outcomes[0]) and "已记录跟进" not in str(outcomes[1]), str(outcomes)[:500]
            assert len(crm.calls) == 1 and "周一" in crm.calls[0]["arguments"]["note"]
            assert (home / "saas-release.json").exists()
        finally:
            desktop.stdin.close()
            if desktop.poll() is None:
                desktop.wait(timeout=10)
            server.should_exit = True
            model.shutdown()
            api_thread.join(timeout=5)
