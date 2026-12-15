from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.organizations.models import AuditEvent, Department
from test_auth import auth_client, credentials
from test_invitations import hidden, signed_in
from test_organizations import organization


def test_department_state_and_context_use_shared_hierarchy(auth_client, organization):
    client = auth_client
    engine, _, alpha, beta, sales, finance, _ = organization
    admin = signed_in(client, "admin@example.com")
    staff = signed_in(client, "employee@example.com")
    path = f"/api/v1/tenants/{alpha}/departments"
    assert client.get(path, headers=staff).status_code == 403
    assert client.get(f"/api/v1/tenants/{beta}/departments", headers=admin).status_code == 404
    assert client.get(path, headers=admin).json()["tenant_name"] == "甲企业"
    assert (
        client.patch(f"{path}/{sales}", headers=admin, json={"active": False}).json()["error"]["code"]
        == "department_in_use"
    )

    with Session(engine) as db, db.begin():
        beta_dept = uuid4()
        db.add(Department(id=beta_dept, tenant_id=beta, name="乙部门"))
    assert client.post(path, headers=admin, json={"name": "跨企业", "parent_id": str(beta_dept)}).status_code == 422
    assert client.patch(f"{path}/{beta_dept}", headers=admin, json={"name": "越界"}).status_code == 404
    assert client.post(path, headers=admin, json={"name": "  销售部 "}).status_code == 409

    renamed = client.patch(f"{path}/{sales}", headers=admin, json={"name": "销售事业部"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["member_count"] == 2
    assert (
        client.get("/api/v1/context", headers=staff).json()["memberships"][0]["departments"][0]["name"] == "销售事业部"
    )
    child = client.post(path, headers=admin, json={"name": "一组", "parent_id": str(sales)}).json()
    cycle = client.patch(f"{path}/{sales}", headers=admin, json={"parent_id": child["id"]})
    assert cycle.json()["error"]["code"] == "department_cycle"
    assert client.patch(f"{path}/{child['id']}", headers=admin, json={"parent_id": str(finance)}).status_code == 200
    assert client.patch(f"{path}/{child['id']}", headers=admin, json={"active": False}).json()["active"] is False
    assert client.patch(f"{path}/{child['id']}", headers=admin, json={"active": True}).json()["active"] is True

    with Session(engine) as db:
        events = db.scalars(select(AuditEvent).where(AuditEvent.object_id == UUID(child["id"]))).all()
        assert [e.action for e in sorted(events, key=lambda e: e.occurred_at)] == [
            "department.created",
            "department.changed",
            "department.changed",
            "department.changed",
        ]


def test_web_department_create_and_scope(auth_client, organization):
    client = auth_client
    _, _, alpha, beta, _, _, _ = organization
    path = f"/enterprise/{alpha}/departments"
    assert client.get(path, follow_redirects=False).status_code == 303
    login = client.get("/account/login")
    account = client.post("/account/login", data={**credentials("admin@example.com"), "csrf": hidden(login, "csrf")})
    assert "企业管理" in account.text
    assert client.get(f"/enterprise/{beta}/departments").status_code == 404
    page = client.get(path)
    assert "甲企业 · 部门" in page.text
    assert client.post(path, data={"csrf": "bad", "name": "研发部", "parent_id": ""}).status_code == 403
    created = client.post(path, data={"csrf": hidden(page, "csrf"), "name": "研发部", "parent_id": ""})
    assert created.status_code == 200
    assert "研发部" in created.text
    assert "乙企业" not in created.text


def test_concurrent_hierarchy_changes_cannot_create_a_cycle(auth_client, organization):
    client = auth_client
    _, _, alpha, _, sales, finance, _ = organization
    admin = signed_in(client, "admin@example.com")
    barrier = Barrier(2)
    path = f"/api/v1/tenants/{alpha}/departments"

    def move(pair):
        source, target = pair
        barrier.wait(timeout=10)
        return client.patch(f"{path}/{source}", headers=admin, json={"parent_id": str(target)})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(move, [(sales, finance), (finance, sales)]))
    assert sorted(response.status_code for response in responses) == [200, 422]
    invalid = next(res for res in responses if res.status_code == 422)
    assert invalid.json()["error"]["code"] == "department_cycle"
