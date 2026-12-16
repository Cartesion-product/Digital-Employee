import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from saas_api.database import database_engine
from saas_api.organizations.models import Department, MemberDepartment, Membership, PlatformRole, Tenant
from test_auth import auth_client, bearer, credentials


@pytest.fixture
def organization(auth_client, empty_database):
    accounts = {}
    for role in ("employee", "admin", "operator", "other"):
        response = auth_client.post("/auth/register", json=credentials(f"{role}@example.com"))
        assert response.status_code == 201
        accounts[role] = response.json()

    alpha, beta, sales, finance, employee, admin, other = (uuid4() for _ in range(7))
    engine = database_engine(empty_database)
    with Session(engine) as db, db.begin():
        db.add_all([Tenant(id=alpha, name="甲企业"), Tenant(id=beta, name="乙企业")])
        db.flush()
        db.add_all(
            [
                Department(id=sales, tenant_id=alpha, name="销售部"),
                Department(id=finance, tenant_id=alpha, name="财务部"),
                Membership(id=employee, tenant_id=alpha, user_id=UUID(accounts["employee"]["id"]), role="employee"),
                Membership(id=admin, tenant_id=alpha, user_id=UUID(accounts["admin"]["id"]), role="admin"),
                Membership(id=other, tenant_id=beta, user_id=UUID(accounts["other"]["id"]), role="employee"),
                PlatformRole(user_id=UUID(accounts["operator"]["id"]), role="operator"),
            ]
        )
        db.flush()
        db.add_all(
            [
                MemberDepartment(tenant_id=alpha, membership_id=employee, department_id=sales),
                MemberDepartment(tenant_id=alpha, membership_id=admin, department_id=sales),
                MemberDepartment(tenant_id=alpha, membership_id=admin, department_id=finance),
            ]
        )
    return engine, accounts, alpha, beta, sales, finance, employee


def context_for(client, role):
    login = client.post("/auth/login", json=credentials(f"{role}@example.com"))
    assert login.status_code == 200
    headers = bearer(login.json()["access_token"])
    result = client.get("/api/v1/context", headers=headers)
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    return result.json()


def test_web_and_bearer_return_the_same_organization_context(auth_client, organization):
    _, accounts, alpha, _, sales, _, employee = organization
    client = auth_client
    assert client.get("/api/v1/context").status_code == 401
    scoped = context_for(client, "employee")
    assert scoped["user_id"] == accounts["employee"]["id"]
    assert scoped["personal_workspace_id"] == accounts["employee"]["personal_workspace_id"]
    assert scoped["platform_permissions"] == []
    assert scoped["memberships"] == [
        {
            "membership_id": str(employee),
            "tenant_id": str(alpha),
            "tenant_name": "甲企业",
            "status": "active",
            "role": "employee",
            "departments": [{"id": str(sales), "name": "销售部"}],
            "permissions": ["catalog.read", "model.invoke"],
            "billing_department_id": str(sales),
        }
    ]

    form = client.get("/account/login")
    csrf = re.search(r'name="csrf" type="hidden" value="([^"]+)"', form.text).group(1)
    account = client.post("/account/login", data={**credentials("employee@example.com"), "csrf": csrf})
    assert account.status_code == 200
    assert all(name in account.text for name in ("甲企业", "销售部", "个人空间"))
    assert "财务部" not in account.text and "乙企业" not in account.text
    assert client.get("/api/v1/context").json() == scoped
    assert client.get("/api/v1/context", headers=bearer("invalid")).status_code == 401


def test_browser_navigation_uses_current_workspace_permissions(auth_client, organization):
    engine, _, alpha, beta, *_ = organization
    auth_client.get("/account/login")
    for role in ("employee", "operator", "admin"):
        data = {**credentials(f"{role}@example.com"), "csrf": auth_client.cookies["hermes_browser"]}
        page = auth_client.post("/account/login", data=data)
        assert page.status_code == 200
        assert ('href="/ops/models"' in page.text) == (role == "operator")
        assert (f'href="/enterprise/{alpha}/agents"' in page.text) == (role == "admin")
        assert str(beta) not in page.text
    with Session(engine) as db, db.begin():
        db.get_one(Tenant, alpha).status = "suspended"
    page = auth_client.get("/account")
    assert "已停用" in page.text and 'href="/enterprise/' not in page.text


def test_permissions_come_from_the_current_membership_and_tenant(auth_client, organization):
    engine, _, alpha, beta, _, _, employee = organization
    client = auth_client
    admin = context_for(client, "admin")
    assert admin["platform_permissions"] == []
    assert "tenant.members.manage" in admin["memberships"][0]["permissions"]
    assert len(admin["memberships"][0]["departments"]) == 2
    assert admin["memberships"][0]["billing_department_id"] is None
    operator = context_for(client, "operator")
    assert "platform.tenants.manage" in operator["platform_permissions"]
    assert operator["memberships"] == []
    assert context_for(client, "other")["memberships"][0]["tenant_id"] == str(beta)

    with Session(engine) as db, db.begin():
        db.get_one(Tenant, alpha).status = "suspended"
    suspended = context_for(client, "employee")["memberships"][0]
    assert suspended["status"] == "suspended"
    assert suspended["permissions"] == [] and suspended["billing_department_id"] is None
    with Session(engine) as db, db.begin():
        membership = db.get_one(Membership, employee)
        membership.status = "removed"
        membership.ended_at = datetime.now(UTC)
    assert context_for(client, "employee")["memberships"] == []


def test_database_rejects_cross_tenant_departments_and_second_active_membership(organization):
    engine, accounts, alpha, beta, sales, _, employee = organization
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(MemberDepartment(tenant_id=beta, membership_id=employee, department_id=sales))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(Department(id=uuid4(), tenant_id=beta, parent_id=sales, name="跨企业子部门"))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(Membership(id=uuid4(), tenant_id=beta, user_id=UUID(accounts["employee"]["id"]), role="employee"))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(Department(id=uuid4(), tenant_id=alpha, name="销售部"))


def test_task_ownership_is_account_scoped_and_idempotent(auth_client, organization):
    _, accounts, alpha, beta, sales, finance, employee = organization
    client = auth_client

    def sign_in(role):
        login = client.post("/auth/login", json=credentials(f"{role}@example.com"))
        assert login.status_code == 200
        return bearer(login.json()["access_token"])

    headers = sign_in("employee")
    other_headers = sign_in("other")
    path = "/api/v1/tasks"
    enterprise = {
        "kind": "enterprise",
        "tenant_id": str(alpha),
        "membership_id": str(employee),
        "department_id": str(sales),
    }
    request = {"request_id": str(uuid4()), "space": enterprise}
    assert client.post(path, json=request).status_code == 401
    for invalid in (
        {**enterprise, "department_id": str(finance)},
        {**enterprise, "tenant_id": str(beta)},
        {**enterprise, "membership_id": str(uuid4())},
    ):
        assert client.post(path, headers=headers, json={**request, "space": invalid}).status_code == 403
    assert client.post(path, headers=headers, json={**request, "payer_id": str(beta)}).status_code == 422

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(lambda _: client.post(path, headers=headers, json=request), range(2))
    assert first.status_code == retry.status_code == 200
    task = first.json()
    assert task == retry.json() == {
        "task_id": task["task_id"], "user_id": accounts["employee"]["id"], "space": enterprise, "payer_id": str(alpha)
    }
    assert first.headers["Cache-Control"] == "no-store"
    task_path = f"{path}/{task['task_id']}"
    assert client.get(task_path, headers=other_headers).status_code == 404

    personal = {"kind": "personal"}
    assert client.post(path, headers=headers, json={**request, "space": personal}).status_code == 409
    start_personal = client.post(path, headers=headers, json={"request_id": str(uuid4()), "space": personal})
    assert start_personal.status_code == 200
    assert start_personal.json()["payer_id"] == accounts["employee"]["personal_workspace_id"]
    assert client.get(task_path, headers=headers).json() == task


def test_task_access_rechecks_department_tenant_and_membership(auth_client, organization):
    engine, _, alpha, _, sales, finance, employee = organization
    client = auth_client
    login = client.post("/auth/login", json=credentials("employee@example.com"))
    headers = bearer(login.json()["access_token"])
    path = "/api/v1/tasks"
    scope = {
        "kind": "enterprise", "tenant_id": str(alpha), "membership_id": str(employee), "department_id": str(sales)
    }
    request = {"request_id": str(uuid4()), "space": scope}
    result = client.post(path, headers=headers, json=request)
    assert result.status_code == 200
    task = result.json()
    task_path = f"{path}/{task['task_id']}"

    with Session(engine) as db, db.begin():
        db.delete(db.get_one(MemberDepartment, (alpha, employee, sales)))
        db.add(MemberDepartment(tenant_id=alpha, membership_id=employee, department_id=finance))
    response = client.get(task_path, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "task_department_unavailable"
    assert client.post(path, headers=headers, json=request).status_code == 403

    next_task = client.post(
        path, headers=headers, json={"request_id": str(uuid4()), "space": {**scope, "department_id": str(finance)}}
    ).json()
    next_path = f"{path}/{next_task['task_id']}"
    with Session(engine) as db, db.begin():
        db.get_one(Tenant, alpha).status = "suspended"
    assert client.get(next_path, headers=headers).status_code == 403
    with Session(engine) as db, db.begin():
        db.get_one(Tenant, alpha).status = "active"
    assert client.get(next_path, headers=headers).json() == next_task

    assert client.post(f"/api/v1/tenants/{alpha}/memberships/me/leave", headers=headers).status_code == 200
    assert client.get(next_path, headers=headers).status_code == 403
    assert client.post(
        path, headers=headers, json={"request_id": str(uuid4()), "space": {"kind": "personal"}}
    ).status_code == 200
