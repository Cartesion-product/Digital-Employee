"""Opt-in end-to-end acceptance against the configured live model provider."""

import json
import html
import os
import re
import socket
from threading import Thread
from time import sleep
from decimal import Decimal
from uuid import UUID

import pytest
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.catalog import PlatformModel
from saas_api.credits import grant_credits
from saas_api.credits_models import CreditAccount, CreditLedgerEntry
from saas_api.model_calls import ModelCall
from saas_api.task_models import TaskOwner
from test_auth import credentials
from test_desktop_billing import AGENT, ELECTRON, run_desktop
from test_enterprise_members import web_login
from test_invitations import hidden


pytestmark = pytest.mark.skipif(
    os.getenv("SAAS_M23_LIVE_MODEL_ACCEPTANCE") != "1" or not AGENT or not ELECTRON,
    reason="run scripts/run_m23_model_acceptance.ps1 to enable isolated live provider and Electron acceptance",
)


def trace_http_responses(app):
    async def traced(scope, receive, send):
        async def send_response(message):
            if message["type"] == "http.response.start" and scope["type"] == "http":
                path = scope.get("path", "")
                if path.startswith(("/auth/", "/api/v1/")):
                    print(f"M23_HTTP {scope['method']} {path} {message['status']}", flush=True)
            await send(message)

        await app(scope, receive, send_response)

    return traced


def test_live_provider_usage_matches_isolated_credit_ledger(auth_client, organization, tmp_path):
    origin = os.environ["SAAS_MODEL_ORIGIN"]
    key = os.environ["SAAS_MODEL_KEY"]
    upstream_model = os.getenv("SAAS_M23_UPSTREAM_MODEL", "deepseek-v4.1-flash")
    client = auth_client
    engine, accounts, _, _, sales, _, _ = organization

    login = web_login(client, "operator@example.com")
    assert login.status_code == 200
    csrf = hidden(client.get("/ops/models/new"), "csrf")
    response = client.post("/ops/models", data={
        "csrf": csrf,
        "code": "m23-live-aliyun",
        "label": "M23 阿里云实测",
        "provider": "阿里云百炼",
        "base_url": origin,
        "api_key": key,
        "upstream_model": upstream_model,
        "timeout": "60",
        "max_tokens": "8",
        "include_usage": "true",
    })
    alert = re.search(r'<p role="alert">([^<]*)</p>', response.text)
    assert response.status_code == 200 and not alert, (
        "model configuration rejected: " + html.unescape(alert.group(1) if alert else "unknown form error")
    )

    with Session(engine) as db, db.begin():
        model = db.scalar(select(PlatformModel).where(PlatformModel.code == "m23-live-aliyun"))
        assert model is not None
        model_id = model.id

    assert client.post(f"/ops/models/{model_id}", data={
        "csrf": csrf, "revision": "1", "action": "enable",
    }).status_code == 200
    assert client.post(f"/ops/models/{model_id}", data={
        "csrf": csrf, "revision": "2", "action": "default",
    }).status_code == 200
    assert client.post(f"/ops/models/{model_id}/rates", data={
        "csrf": csrf, "revision": "3", "input_points": "0.0001", "output_points": "0.0001",
    }).status_code == 200

    with Session(engine) as db, db.begin():
        account = db.scalar(select(CreditAccount).where(
            CreditAccount.personal_workspace_id == UUID(accounts["employee"]["personal_workspace_id"])
        ))
        assert account is not None
        grant_credits(
            db,
            account.id,
            Decimal("0.01"),
            source_type="m23-live-acceptance",
            source_key="isolated-run",
            idempotency_key="m23-live-acceptance-isolated-run",
        )

    login = client.post("/auth/login", json=credentials("employee@example.com"))
    assert login.status_code == 200
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        api = uvicorn.Server(uvicorn.Config(trace_http_responses(client.app), log_level="error", access_log=False))
        api_thread = Thread(target=api.run, kwargs={"sockets": [sock]}, daemon=True)
        api_thread.start()
        try:
            for _ in range(100):
                if api.started:
                    break
                sleep(0.1)
            assert api.started
            origin_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            desktop_result = run_desktop(
                tmp_path,
                origin_url,
                accounts["employee"],
                login.json(),
                sales,
                script="scripts/test-saas-live-model.mjs",
            )
        finally:
            api.should_exit = True
            api_thread.join(timeout=10)

    assert desktop_result == {"answer_visible": True}
    results = []
    with Session(engine) as db:
        calls = db.scalars(
            select(ModelCall)
            .join(TaskOwner, TaskOwner.id == ModelCall.task_id)
            .where(TaskOwner.user_id == UUID(accounts["employee"]["id"]))
            .order_by(ModelCall.started_at)
        ).all()
        assert calls and any(call.streaming for call in calls)
        for record in calls:
            assert record.state == "success" and record.http_status == 200, {
                "id": str(record.id),
                "state": record.state,
                "streaming": record.streaming,
                "http_status": record.http_status,
                "error": record.error,
                "usage": record.usage,
                "duration_ms": record.duration_ms,
            }
            assert record.usage is not None
            assert type(record.usage.get("prompt_tokens")) is int
            assert type(record.usage.get("completion_tokens")) is int
            assert record.billing_state == "settled" and record.charged_units is not None
            ledger_entry = db.scalar(select(CreditLedgerEntry).where(
                CreditLedgerEntry.reservation_id == record.reservation_id
            ))
            assert ledger_entry is not None
            assert ledger_entry.entry_type == "spend"
            assert -ledger_entry.amount_units == record.charged_units
            results.append({
                "request_id": f"{record.id.hex[:8]}…{record.id.hex[-4:]}",
                "streaming": record.streaming,
                "http_status": record.http_status,
                "usage": record.usage,
                "duration_ms": record.duration_ms,
                "first_byte_ms": record.first_byte_ms,
                "charged_units": record.charged_units,
                "ledger_units": -ledger_entry.amount_units,
            })

    print("M23_LIVE_MODEL_ACCEPTANCE=" + json.dumps({
        "provider": "aliyun-maas",
        "upstream_model": upstream_model,
        "environment": "isolated-postgresql-test",
        "calls": results,
        "provider_console_invoice_checked": False,
    }, ensure_ascii=False, separators=(",", ":")))
