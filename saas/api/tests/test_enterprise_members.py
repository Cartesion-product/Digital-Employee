from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.organizations.models import AuditEvent
from test_auth import auth_client, credentials
from test_invitations import RECIPIENT, code_from, hidden, mailbox, register_recipient, signed_in
from test_organizations import organization


def web_login(client, email):
    login = client.get("/account/login")
    return client.post("/account/login", data={**credentials(email), "csrf": hidden(login, "csrf")})


def test_enterprise_member_ui_invitation_reassignment_removal_and_personal_scope(auth_client, organization, mailbox):
    client = auth_client
    _, _, alpha, beta, sales, finance, _ = organization
    person = register_recipient(client)
    recipient = signed_in(client, RECIPIENT)
    admin = signed_in(client, "admin@example.com")
    invite_page = f"/enterprise/{alpha}/invitations"
    members_path = f"/enterprise/{alpha}/members"
    api = f"/api/v1/tenants/{alpha}"
    assert web_login(client, "admin@example.com").status_code == 200
    assert client.get(f"/enterprise/{beta}/members").status_code == 404
    assert client.get(f"/api/v1/tenants/{beta}/invitations", headers=admin).status_code == 404
    page = client.get(invite_page)
    assert "邀请员工" in page.text
    assert client.post(invite_page, data={"email": RECIPIENT, "csrf": "bad"}).status_code == 403
    fields = {
        "email": RECIPIENT,
        "csrf": hidden(page, "csrf"),
        "key": hidden(page, "key"),
        "department_ids": [str(sales), str(finance)],
    }
    opened = client.post(invite_page, data=fields)
    assert opened.status_code == 200, opened.text
    assert RECIPIENT in opened.text and "销售部" in opened.text and "财务部" in opened.text
    data = client.get(f"{api}/invitations", headers=admin).json()["items"]
    assert len(data) == 1 and data[0]["email"] == RECIPIENT and len(data[0]["departments"]) == 2
    invite = data[0]
    assert client.post(invite_page, data=fields).status_code == 200
    assert len(mailbox) == 1
    code_old = code_from(mailbox[0])
    retry = client.post(f"{api}/invitations/{invite['id']}/resend", headers={**admin, "Idempotency-Key": "retry"})
    assert retry.status_code == 200
    assert retry.json()["id"] == invite["id"]
    code_new = code_from(mailbox[1])
    assert code_old != code_new
    accept = f"/api/v1/invitations/{invite['id']}/accept"
    assert client.post(accept, headers=recipient, json={"code": code_old}).status_code == 404
    accepted = client.post(accept, headers=recipient, json={"code": code_new})
    assert accepted.status_code == 200
    member_id = accepted.json()["membership_id"]
    assert client.get(f"{api}/members", headers=recipient).status_code == 403
    panel = client.get(members_path, params={"q": RECIPIENT})
    assert panel.status_code == 200 and RECIPIENT in panel.text
    assert "employee@example.com" not in panel.text
    assert client.get(f"{api}/members", params={"q": RECIPIENT}, headers=admin).json()["items"][0]["id"] == member_id
    reassigned = client.post(
        f"{members_path}/{member_id}",
        data={
            "csrf": hidden(panel, "csrf"),
            "role": "employee",
            "department_ids": str(sales),
        },
    )
    assert reassigned.status_code == 200, reassigned.text
    active = client.get("/api/v1/context", headers=recipient).json()
    assert active["memberships"][0]["billing_department_id"] == str(sales)
    removed = client.post(f"{members_path}/{member_id}", data={"csrf": hidden(reassigned, "csrf"), "status": "removed"})
    assert removed.status_code == 200
    assert "已移除" in removed.text
    assert client.get(f"{api}/members", headers=recipient).status_code == 404
    personal = client.get("/api/v1/context", headers=recipient).json()
    assert personal["personal_workspace_id"] == person["personal_workspace_id"]
    assert personal["memberships"] == []
    assert client.get("/api/v1/context", headers=admin).json()["memberships"][0]["role"] == "admin"


def test_web_admin_handoff_transfers_roles_atomically_and_allows_previous_admin_to_leave(auth_client, organization):
    client = auth_client
    engine, accounts, alpha, beta, _, _, employee = organization
    admin = signed_in(client, "admin@example.com")
    successor = signed_in(client, "employee@example.com")
    assert web_login(client, "admin@example.com").status_code == 200
    path = f"/enterprise/{alpha}/members"
    page = client.get(path)
    csrf = hidden(page, "csrf")
    assert client.post(f"{path}/leave", data={"csrf": csrf}).status_code == 409
    assert client.post(f"/enterprise/{beta}/members/{employee}/transfer", data={"csrf": csrf}).status_code == 404
    transferred = client.post(f"{path}/{employee}/transfer", data={"csrf": csrf})
    assert transferred.url.path == "/account"
    assert transferred.status_code == 200
    assert client.get(path).status_code == 403
    assert client.get("/api/v1/context", headers=admin).json()["memberships"][0]["role"] == "employee"
    assert client.get("/api/v1/context", headers=successor).json()["memberships"][0]["role"] == "admin"
    client.post(f"{path}/leave", data={"csrf": csrf})
    person = client.get("/api/v1/context", headers=admin).json()
    assert person["memberships"] == [] and person["personal_workspace_id"] == accounts["admin"]["personal_workspace_id"]
    with Session(engine) as db:
        event = db.scalars(select(AuditEvent).where(AuditEvent.action == "membership.admin_transferred")).one()
        assert event.tenant_id == alpha and event.object_id == employee
        assert event.actor_id == UUID(accounts["admin"]["id"])
