from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.billing import latest_rate, plan
from saas_api.catalog import BEIJING, ModelRate, PlatformModel
from saas_api.organizations.models import AuditEvent
from test_auth import error
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in


def test_operator_controls_catalog_and_rates(auth_client, organization):
    client = auth_client
    engine, *_ = organization
    path = "/ops/models"
    web_login(client, "admin@example.com")
    assert client.get(path).status_code == 403
    csrf = hidden(client.get("/account"), "csrf")
    data = {"code": "new-model", "label": "企业模型", "provider": "测试服务", "upstream_model": "remote-v2",
            "base_url": "https://models.example.com/v1", "api_key": "test-key-not-real"}
    assert client.post(path, data={**data, "csrf": csrf}).status_code == 403
    web_login(client, "operator@example.com")
    csrf = hidden(client.get(path), "csrf")
    assert client.post(path, data={**data, "csrf": "invalid"}).status_code == 403
    assert client.post(path, data={**data, "csrf": csrf}).status_code == 200
    assert client.post(path, data={**data, "csrf": csrf}).status_code == 409
    headers = signed_in(client, "employee@example.com")

    def catalog():
        return client.get("/api/v1/models", headers=headers).json()

    assert "new-model" not in catalog()["models"]
    with Session(engine) as db:
        model = db.scalar(select(PlatformModel).where(PlatformModel.code == "new-model"))
        path += f"/{model.id}"
    change = {"csrf": csrf, "revision": "1", "action": "enable"}
    assert client.post(path, data=change).status_code == 200
    assert client.post(path, data=change).status_code == 409
    assert catalog()["labels"]["new-model"] == "企业模型"
    rate = {"csrf": csrf, "revision": "2", "input_points": "10", "output_points": "30"}
    assert "0.16 积分" in client.post(path + "/preview", data=rate).text
    assert client.post(path + "/rates", data={**rate, "input_points": "-1"}).status_code == 422
    assert client.post(path + "/rates", data=rate).status_code == 200
    assert client.post(path + "/rates", data={**rate, "revision": "3", "input_points": "50"}).status_code == 200
    assert client.post(path, data={**change, "revision": "4", "action": "default"}).status_code == 200
    assert catalog()["default"] == "new-model"
    assert client.post(path, data={**change, "revision": "5", "action": "disable"}).status_code == 409
    with Session(engine) as db:
        assert list(db.scalars(select(ModelRate.input_points).order_by(ModelRate.revision))) == [10, 50]
        assert len(db.scalars(select(AuditEvent).where(AuditEvent.action.like("model.%"))).all()) == 5
        previous = db.scalar(select(PlatformModel).where(PlatformModel.code == "deepseek-v4.1-flash"))
        target = f"/ops/models/{previous.id}"
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "personal"}, "request_id": str(uuid4()),
    }).json()
    assert client.post(target, data={**change, "revision": "2", "action": "disable"}).status_code == 200
    assert "deepseek-v4.1-flash" not in catalog()["models"]
    denied = client.post(f"/api/v1/tasks/{task['task_id']}/chat/completions", headers=headers,
                         json={"model": "deepseek-v4.1-flash", "messages": [{}]})
    error(denied, 422, "model_denied")

def test_scheduled_rate_uses_beijing_time_and_preserves_inflight_charges(auth_client, organization):
    engine, *_ = organization
    web_login(auth_client, "operator@example.com")
    csrf = hidden(auth_client.get("/ops/models"), "csrf")
    with Session(engine) as db:
        model = db.scalar(select(PlatformModel).where(PlatformModel.is_default))
        path = f"/ops/models/{model.id}"
    now = datetime.now(BEIJING)
    activation = (now + timedelta(days=1)).replace(second=0, microsecond=0)
    scheduled = activation.strftime("%Y-%m-%dT%H:%M")
    form = {"csrf": csrf, "revision": model.revision, "input_points": "1", "output_points": "2"}
    assert auth_client.post(path + "/rates", data={**form, "effective_at": ""}).status_code == 200
    with Session(engine) as db:
        snapshot = plan(db, model, b"{}")
    form.update(revision=model.revision + 1, input_points="11", effective_at=scheduled)
    for bad in ("not-a-date", "2020-01-01T10:00"):
        assert auth_client.post(path + "/rates", data={**form, "effective_at": bad}).status_code == 422
    preview = auth_client.post(path + "/preview", data=form)
    assert hidden(preview, "effective_at") == scheduled and "北京时间" in preview.text
    result = auth_client.post(path + "/rates", data=form)
    assert "待生效" in result.text and "1.0000 / 2.0000" in result.text
    assert auth_client.post(path + "/rates", data=form).status_code == 409
    with Session(engine) as db:
        assert plan(db, model, b"{}") == snapshot
        assert latest_rate(db, model, at=activation - timedelta(microseconds=1)).input_points == 1
        assert latest_rate(db, model, at=activation).input_points == 11
        assert snapshot.input_rate_units == 10000
    form.update(revision=model.revision + 2, input_points="13")
    assert auth_client.post(path + "/rates", data=form).status_code == 200
    with Session(engine) as db:
        assert latest_rate(db, model, at=activation).input_points == 13
        assert plan(db, model, b"{}") == snapshot


def test_employee_limits_apply_to_bound_task_and_not_personal_space(auth_client, organization):
    client = auth_client
    _, _, alpha, beta, sales, _, employee = organization
    headers = signed_in(client, "employee@example.com")
    web_login(client, "admin@example.com")
    root = f"/enterprise/{alpha}/models"
    page = client.get(root)
    assert "成员可用模型" in page.text
    csrf = hidden(page, "csrf")
    policy = {"csrf": csrf, "mode": "custom", "revision": "0", "codes": ["qwen-plus", "qwen-flash"]}
    assert client.post(f"/enterprise/{beta}/models", data=policy).status_code == 404
    assert client.post(root, data=policy).status_code == 200
    assert client.post(root, data=policy).status_code == 409
    target = f"{root}/{employee}"
    assert client.post(target, data={**policy, "codes": ["deepseek-v4.1-flash"]}).status_code == 422
    assert client.post(target, data={**policy, "codes": ["qwen-plus"]}).status_code == 200
    task = client.post("/api/v1/tasks", headers=headers, json={
        "space": {"kind": "enterprise", "tenant_id": str(alpha), "department_id": str(sales),
                  "membership_id": str(employee)}, "request_id": str(uuid4()),
    }).json()["task_id"]
    assert client.get("/api/v1/models", headers=headers).json()["default"] == "deepseek-v4.1-flash"
    assert client.get(f"/api/v1/models?tenant_id={beta}", headers=headers).status_code == 404
    assert client.get(f"/api/v1/models?tenant_id={alpha}", headers=headers).json()["models"] == ["qwen-plus"]
    assert client.get(f"/api/v1/models?task_id={task}", headers=headers).json()["default"] == "qwen-plus"
    assert client.post(target, data={**policy, "codes": [], "revision": "1"}).status_code == 200
    assert client.get(f"/api/v1/models?task_id={task}", headers=headers).json()["models"] == []
    error(client.post(f"/api/v1/tasks/{task}/chat/completions", headers=headers,
                      json={"model": "qwen-plus", "messages": [{}]}), 422, "model_denied")
    assert client.post(target, data={**policy, "mode": "inherit", "revision": "2"}).status_code == 200
    assert client.get(f"/api/v1/models?task_id={task}", headers=headers).json()["models"] == ["qwen-flash", "qwen-plus"]
