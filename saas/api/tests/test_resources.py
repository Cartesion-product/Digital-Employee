from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.organizations.models import AuditEvent, Department, Membership, Tenant
from saas_api.organizations.resource_models import Resource, Version
from test_auth import auth_client, error
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in
from test_organizations import organization

SKILL = dict(name="整理拜访记录", description="提取后续行动", entry="SKILL.md", version="1.0.0",
             manifest=["SKILL.md"], files={"SKILL.md": "整理联系人"}, changes="首版")
MCP = dict(name="测试客户系统", tools=["customer.read"], url="https://crm.example.com/mcp", authorization="employee")


def create(client, headers, url, body):
    result = client.post(url, headers={**headers, "Idempotency-Key": str(uuid4())}, json=body)
    assert result.status_code == 201, result.text
    return result.json()


def test_pinned_sales_agent_and_revalidation(auth_client, organization):
    client = auth_client
    engine, _, alpha, _, sales, _, _ = organization
    headers = signed_in(client, "admin@example.com")
    url = f"/api/v1/tenants/{alpha}"
    skill = create(client, headers, url + "/skills", SKILL)
    connector = create(client, headers, url + "/connectors", MCP)
    ref = dict(version_id=connector["version_id"], tool="customer.read")
    body = dict(name="客户跟进助手", role="销售助理", steps="整理记录", skills=[skill["version_id"]],
                tools=[ref], departments=[str(sales)], model_preference="deepseek-v4.1-flash")
    headers["Idempotency-Key"] = "draft"
    def post(data):
        return client.post(url + "/agents", headers=headers, json=data)

    error(post({**body, "tools": [{**ref, "tool": "customer.delete"}]}), 422, "tool_denied")
    error(post({**body, "skills": [str(uuid4())]}), 422, "missing_dependency")
    error(post({**body, "role": "api_key=example"}), 422, "secret_detected")
    error(post({**body, "model_preference": "custom"}), 422, "model_denied")
    draft = post(body)
    assert draft.status_code == 201, draft.text
    assert post(body).json() == draft.json()
    error(post({**body, "role": "已修改"}), 409, "idempotency_conflict")
    path = f'{url}/agents/{draft.json()["id"]}'
    change = {"revision": 1, "definition": {**body, "steps": "记录回访时间"}}
    assert client.patch(path, headers=headers, json=change).status_code == 200
    error(client.patch(path, headers={**headers, "Idempotency-Key": "other"}, json=change), 409, "resource_changed")
    skill_path = f'{url}/skills/{skill["id"]}'
    assert client.patch(skill_path, headers=headers, json={
        "revision": 1, "definition": {**SKILL, "version": "2", "files": {"SKILL.md": "新版"}}
    }).status_code == 200
    history = client.get(skill_path, headers=headers, params={"version_id": skill["version_id"]}).json()
    assert history["definition"]["files"] == SKILL["files"]
    assert len(history["versions"]) == 2

    def preview():
        return client.post(path + "/preview", headers=headers, json={"revision": 2})

    result = preview().json()
    assert result["skills"][0]["version"] == "1.0.0"
    assert result["connectors"][0]["tools"] == ["customer.read"]
    assert result["template"]["steps"] == "记录回访时间"
    assert result["model_access"] == {"allowed": 2, "alternative": 0, "blocked": 0}
    with Session(engine) as db, db.begin():
        db.scalar(select(Membership).where(Membership.tenant_id == alpha, Membership.role == "employee")).model_codes = [
            "qwen-plus"
        ]
    assert preview().json()["model_access"] == {"allowed": 1, "alternative": 1, "blocked": 0}
    with Session(engine) as db, db.begin():
        db.get(Tenant, alpha).model_codes = ["qwen-plus"]
        assert len(db.scalars(select(AuditEvent).where(AuditEvent.action == "agents.saved")).all()) == 2
    error(preview(), 422, "model_denied")
    with Session(engine) as db, db.begin():
        db.get(Tenant, alpha).model_codes = None
        db.get(Department, sales).active = False
    error(preview(), 422, "invalid_departments")
    with Session(engine) as db, db.begin():
        db.get(Department, sales).active = True
    conn = f'{url}/connectors/{connector["id"]}'
    error(client.post(conn + "/test", headers=headers, json={"revision": 1}), 422, "endpoint_not_approved")
    client.patch(conn, headers=headers, json={"revision": 1, "definition": {**MCP, "tools": ["another"]}})
    error(preview(), 422, "tool_denied")
    assert client.post(skill_path + "/disable", headers=headers, json={"revision": 2}).status_code == 200
    error(preview(), 422, "dependency_disabled")
    assert client.get(skill_path, headers=headers).json()["active"] is False


def test_tenant_roles_cross_references_and_upload_integrity(auth_client, organization):
    client = auth_client
    engine, _, alpha, beta, sales, _, _ = organization
    admin = signed_in(client, "admin@example.com")
    url = f"/api/v1/tenants/{alpha}"
    for user in ("employee", "operator"):
        result = client.get(url + "/skills", headers=signed_in(client, f"{user}@example.com"))
        assert result.status_code in (403, 404)
    with Session(engine) as db, db.begin():
        db.scalar(select(Membership).where(Membership.tenant_id == beta)).role = "admin"
    other = signed_in(client, "other@example.com")
    base = f"/api/v1/tenants/{beta}"
    foreign = create(client, other, base + "/skills", SKILL)
    foreign_mcp = create(client, other, base + "/connectors", MCP)
    assert client.get(url + "/skills/" + foreign["id"], headers=admin).status_code == 404
    assert client.get(url + "/skills", headers=other).status_code == 404
    admin["Idempotency-Key"] = "attempt"
    for extra, code in [
        ({"entry": "missing.md"}, "entry_missing"),
        ({"manifest": ["bad.txt"]}, "manifest_mismatch"),
        ({"files": {"SKILL.md": "password=example"}}, "secret_detected"),
        ({"files": {"SKILL.md": "a", "../b.md": "b"}, "manifest": ["SKILL.md", "../b.md"]}, "invalid_file"),
        ({"dependencies": [foreign["version_id"]]}, "missing_dependency"),
    ]:
        error(client.post(url + "/skills", headers=admin, json={**SKILL, **extra}), 422, code)
    body = dict(name="助理", role="分析", steps="整理", departments=[str(sales)])
    for ref in [{"skills": [foreign["version_id"]]},
                {"tools": [dict(version_id=foreign_mcp["version_id"], tool="customer.read")]}]:
        error(client.post(url + "/agents", headers=admin, json={**body, **ref}), 422, "missing_dependency")
    with Session(engine) as db:
        assert not db.scalar(select(Resource).where(Resource.tenant_id == alpha))
        assert not db.scalar(select(Version).where(Version.tenant_id == alpha))
    first = create(client, admin, url + "/skills", SKILL)
    second = create(client, admin, url + "/skills", {**SKILL, "name": "简报", "dependencies": [first["version_id"]]})
    error(client.post(url + "/agents", headers=admin, json={**body, "skills": [second["version_id"]]}),
          422, "missing_dependency")
    page = client.get(url + "/skills?limit=1", headers=admin).json()
    assert page["next_cursor"]
    assert len(client.get(url + "/skills?cursor=" + page["next_cursor"], headers=admin).json()["items"]) == 1


def test_web_multipart_and_csrf(auth_client, organization):
    client = auth_client
    _, _, alpha, _, _, _, _ = organization
    path = f"/enterprise/{alpha}/skills"
    web_login(client, "admin@example.com")
    page = client.get(path + "/new")
    fields = {k: hidden(page, k) for k in ("csrf", "revision", "key")}
    fields.update({k: v for k, v in SKILL.items() if isinstance(v, str)}, manifest="SKILL.md")
    files = {"files": ("SKILL.md", "整理记录".encode(), "text/markdown")}
    assert client.post(path, data={**fields, "csrf": "bad"}, files=files).status_code == 403
    failure = client.post(path, data={**fields, "entry": "other.md"}, files=files)
    assert failure.status_code == 422 and "other.md" in failure.text
    result = client.post(path, data=fields, files=files)
    assert result.status_code == 200 and "整理记录" in result.text
    assert client.post(path, data=fields, files=files).url == result.url
    assert client.post(f"/api/v1/tenants/{alpha}/skills", headers={"Idempotency-Key": "x"}, json=SKILL).status_code == 403
