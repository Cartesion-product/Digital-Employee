import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from smtplib import SMTPException
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.auth.recovery import RecoveryMail
from saas_api.auth.service import digest
from saas_api.organizations.models import AuditEvent, Invitation, Membership
from test_auth import auth_client, bearer, credentials
from test_organizations import organization

API = "/api/v1"
RECIPIENT = "invitee@example.com"


@pytest.fixture(autouse=True)
def mailbox(monkeypatch):
    messages = []
    monkeypatch.setenv("SAAS_SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(RecoveryMail, "deliver", lambda self, to, subject, body: messages.append((to, subject, body)))
    return messages


def signed_in(client, email):
    response = client.post("/auth/login", json=credentials(email))
    assert response.status_code == 200, response.text
    return bearer(response.json()["access_token"])


def register_recipient(client):
    result = client.post("/auth/register", json=credentials(RECIPIENT))
    assert result.status_code == 201, result.text
    return result.json()


def create_invitation(client, tenant, headers, department_ids=(), key=None):
    return client.post(
        f"{API}/tenants/{tenant}/invitations",
        json={"email": RECIPIENT, "department_ids": [str(dept) for dept in department_ids]},
        headers={**headers, "Idempotency-Key": key or str(uuid4())},
    )


def code_from(message):
    recipient, _subject, body = message
    assert recipient == RECIPIENT
    return re.search(r"Invitation code: ([A-Za-z0-9_-]{43})", body).group(1)


def hidden(response, name):
    return re.search(rf'name="{name}" type="hidden" value="([^"]+)"', response.text).group(1)


def test_mailbox_proof_web_acceptance_and_idempotent_replay(auth_client, organization, mailbox):
    client = auth_client
    engine, _, alpha, _, sales, _, _ = organization
    account = register_recipient(client)
    manager = signed_in(client, "admin@example.com")
    member = signed_in(client, RECIPIENT)
    key = "same-issue"
    created = create_invitation(client, alpha, manager, [sales], key=key)
    assert created.status_code == 201, created.text
    invitation = created.json()
    code = code_from(mailbox[0])
    assert invitation["delivery"] == "sent"
    assert code not in created.text
    assert create_invitation(client, alpha, manager, [sales], key=key).json() == invitation
    assert len(mailbox) == 1
    assert create_invitation(client, alpha, manager, key=key).status_code == 409

    assert client.get(f"{API}/invitations", headers=member).json() == []
    preview = client.post(f"{API}/invitations/preview", headers=member, json={"code": code})
    assert preview.json()["id"] == invitation["id"]
    assert client.post(f"{API}/invitations/preview", headers=manager, json={"code": code}).status_code == 404
    assert client.get("/join").status_code == 401
    login = client.get("/account/login")
    assert (
        client.post("/account/login", data={**credentials(RECIPIENT), "csrf": hidden(login, "csrf")}).status_code == 200
    )
    assert client.post("/join", data={"code": code, "csrf": "bad"}).status_code == 403
    page = client.get("/join")
    confirmation = client.post("/join", data={"code": code, "csrf": hidden(page, "csrf")})
    assert confirmation.status_code == 200 and "销售部" in confirmation.text
    assert client.get(f"{API}/context").json()["memberships"] == []

    done = client.post("/join", data={name: hidden(confirmation, name) for name in ("csrf", "code", "accept")})
    assert done.status_code == 200 and "邀请已接受" in done.text
    memberships = client.get(f"{API}/context").json()["memberships"]
    assert memberships[0]["tenant_id"] == str(alpha)
    assert memberships[0]["departments"] == [{"id": str(sales), "name": "销售部"}]
    assert (
        client.get(f"{API}/context", headers=member).json()["personal_workspace_id"] == account["personal_workspace_id"]
    )
    endpoint = f"{API}/invitations/{invitation['id']}/accept"
    replay = client.post(endpoint, headers=member, json={"code": code})
    assert replay.json()["membership_id"] == memberships[0]["membership_id"]

    with Session(engine) as db:
        stored = db.get_one(Invitation, UUID(invitation["id"]))
        assert stored.code_digest == digest(code) and stored.code_digest != code
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.tenant_id == alpha).order_by(AuditEvent.occurred_at)
        ).all()
        assert [event.action for event in events] == ["invitation.created", "membership.joined"]
        assert events[-1].request_id == done.headers["X-Request-ID"]


def test_role_scope_revoked_expired_and_bad_delivery(auth_client, organization, mailbox, monkeypatch):
    client = auth_client
    engine, _, alpha, beta, sales, _, _ = organization
    register_recipient(client)
    manager = signed_in(client, "admin@example.com")
    member = signed_in(client, "employee@example.com")
    operator = signed_in(client, "operator@example.com")
    recipient = signed_in(client, RECIPIENT)
    assert create_invitation(client, alpha, member, [sales]).status_code == 403
    assert create_invitation(client, alpha, operator, [sales]).status_code == 404
    assert create_invitation(client, beta, manager, [sales]).status_code == 404
    assert create_invitation(client, alpha, manager, [uuid4()]).status_code == 422

    revoked = create_invitation(client, alpha, manager, [sales]).json()
    code = code_from(mailbox[-1])
    assert client.post(f"{API}/tenants/{beta}/invitations/{revoked['id']}/revoke", headers=manager).status_code == 404
    assert (
        client.post(
            f"{API}/tenants/{alpha}/invitations/{revoked['id']}/revoke",
            headers=manager,
        ).json()["status"]
        == "revoked"
    )
    assert (
        client.post(f"{API}/invitations/{revoked['id']}/accept", headers=recipient, json={"code": code}).status_code
        == 410
    )

    expired = create_invitation(client, alpha, manager).json()
    with Session(engine) as db, db.begin():
        db.get_one(Invitation, UUID(expired["id"])).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    response = client.post(
        f"{API}/invitations/{expired['id']}/accept", headers=recipient, json={"code": code_from(mailbox[-1])}
    )
    assert response.status_code == 410

    def fail(*args):
        raise SMTPException("test mailbox delivery failed")

    monkeypatch.setattr(RecoveryMail, "deliver", fail)
    sent = create_invitation(client, alpha, manager, key="delivery-failure")
    assert sent.status_code == 201
    assert sent.json()["delivery"] == "failed"
    assert create_invitation(client, alpha, manager, key="delivery-failure").json() == sent.json()


def test_two_enterprises_cannot_enroll_the_same_recipient_concurrently(auth_client, organization, mailbox):
    client = auth_client
    engine, accounts, alpha, beta, sales, _, _ = organization
    with Session(engine) as db, db.begin():
        db.scalar(
            select(Membership).where(Membership.tenant_id == beta, Membership.user_id == UUID(accounts["other"]["id"]))
        ).role = "admin"
    recipient = register_recipient(client)
    first = create_invitation(client, alpha, signed_in(client, "admin@example.com"), [sales]).json()
    second = create_invitation(client, beta, signed_in(client, "other@example.com")).json()
    headers = signed_in(client, RECIPIENT)
    barrier = Barrier(2)

    def accept(pair):
        invitation, mail = pair
        barrier.wait(timeout=10)
        return client.post(
            f"{API}/invitations/{invitation['id']}/accept", headers=headers, json={"code": code_from(mail)}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, zip((first, second), mailbox, strict=True)))
    assert sorted(result.status_code for result in results) == [200, 409]
    assert (
        next(result for result in results if result.status_code == 409).json()["error"]["code"]
        == "active_membership_exists"
    )
    with Session(engine) as db:
        memberships = db.scalars(
            select(Membership).where(
                Membership.user_id == UUID(recipient["id"]),
                Membership.status == "active",
            )
        ).all()
    assert len(memberships) == 1


def test_member_changes_are_scoped_and_audited_with_live_permissions(auth_client, organization):
    client = auth_client
    _, _, alpha, beta, _, finance, employee = organization
    employee_headers = signed_in(client, "employee@example.com")
    admin_headers = signed_in(client, "admin@example.com")
    operator_headers = signed_in(client, "operator@example.com")
    member_route = f"{API}/tenants/{alpha}/members/{employee}"
    audit_route = f"{API}/tenants/{alpha}/audit"
    ops_route = f"{API}/ops/tenants/{alpha}"

    assert client.patch(member_route, headers=employee_headers, json={"role": "admin"}).status_code == 403
    assert (
        client.patch(
            f"{API}/tenants/{beta}/members/{employee}", headers=admin_headers, json={"role": "admin"}
        ).status_code
        == 404
    )
    assert client.get(audit_route, headers=operator_headers).status_code == 404
    assert client.patch(ops_route, headers=admin_headers, json={"status": "suspended"}).status_code == 403

    original = client.get(f"{API}/context", headers=employee_headers).json()
    changed = client.patch(member_route, headers=admin_headers, json={"department_ids": [str(finance)]})
    assert changed.status_code == 200
    assert changed.json()["department_ids"] == [str(finance)]
    assert client.get(f"{API}/context", headers=employee_headers).json()["memberships"][0][
        "billing_department_id"
    ] == str(finance)
    assert client.get(audit_route, headers=employee_headers).status_code == 403

    suspended = client.patch(ops_route, headers=operator_headers, json={"status": "suspended"})
    assert suspended.json() == {"status": "suspended"}
    scoped = client.get(f"{API}/context", headers=employee_headers).json()
    assert scoped["memberships"][0]["permissions"] == []
    assert scoped["personal_workspace_id"] == original["personal_workspace_id"]
    assert client.patch(ops_route, headers=operator_headers, json={"status": "active"}).status_code == 200

    admin_context = client.get(f"{API}/context", headers=admin_headers).json()["memberships"][0]
    leave_route = f"{API}/tenants/{alpha}/memberships/me/leave"
    assert client.post(leave_route, headers=admin_headers).json()["error"]["code"] == "last_tenant_admin"
    assert client.patch(member_route, headers=admin_headers, json={"role": "admin"}).status_code == 200
    assert client.post(leave_route, headers=admin_headers).json()["status"] == "left"
    removed = client.patch(
        f"{API}/tenants/{alpha}/members/{admin_context['membership_id']}",
        headers=employee_headers,
        json={"status": "removed"},
    )
    assert removed.status_code == 409
    assert client.get(f"{API}/context", headers=admin_headers).json()["memberships"] == []

    events = client.get(audit_route, headers=employee_headers).json()
    assert {event["action"] for event in events} == {
        "membership.departments_changed",
        "tenant.suspended",
        "tenant.resumed",
        "membership.role_changed",
        "membership.left",
    }
    assert (
        next(event for event in events if event["action"] == "tenant.suspended")["request_id"]
        == suspended.headers["X-Request-ID"]
    )
    assert client.get(f"{API}/tenants/{beta}/audit", headers=employee_headers).status_code == 404
