import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from saas_api.auth.recovery import RecoveryMail
from saas_api.auth.schemas import Credentials
from saas_api.auth.service import AuthService
from saas_api.bootstrap_operator import initialize_operator
from saas_api.database import database_engine
from saas_api.errors import ApiError
from saas_api.organizations.models import AuditEvent, PlatformRole, Tenant
from test_auth import auth_client, credentials
from test_invitations import hidden, signed_in


@pytest.fixture(autouse=True)
def console_mail(monkeypatch):
    sent = []
    monkeypatch.setenv("SAAS_SMTP_HOST", "relay.example.test")
    monkeypatch.setattr(RecoveryMail, "deliver", lambda _self, email, _subject, body: sent.append((email, body)))
    return sent


def register(client, email):
    response = client.post("/auth/register", json=credentials(email))
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
def operator(auth_client, empty_database):
    account = register(auth_client, "ops@example.com")
    engine = database_engine(empty_database)
    auth = AuthService(engine)
    assert initialize_operator(auth, Credentials(**credentials(account["email"]))) is True
    return auth, account, signed_in(auth_client, account["email"])


def test_initial_operator_bootstrap_is_once_and_authenticated(auth_client, operator):
    auth, account, _ = operator
    assert initialize_operator(auth, Credentials(**credentials(account["email"]))) is False
    register(auth_client, "ordinary@example.com")
    with pytest.raises(ApiError) as rejected:
        initialize_operator(auth, Credentials(**credentials("ordinary@example.com")))
    assert rejected.value.code == "operator_already_initialized"
    with pytest.raises(ApiError) as wrong_password:
        initialize_operator(auth, Credentials(**credentials(account["email"], "wrong password")))
    assert wrong_password.value.code == "invalid_credentials"
    with auth.sessions() as db:
        assert len(db.scalars(select(PlatformRole)).all()) == 1
        event = db.scalars(select(AuditEvent)).one()
        assert event.action == "platform.operator_initialized"
        assert event.tenant_id is None


def test_operator_web_opening_invites_first_admin_and_preserves_personal_space(auth_client, operator, console_mail):
    client = auth_client
    auth, account, headers = operator
    prospective = register(client, "first-admin@example.com")
    ordinary = signed_in(client, prospective["email"])
    assert client.get("/api/v1/ops/tenants", headers=ordinary).status_code == 403
    assert (
        client.post(
            "/api/v1/ops/tenants",
            headers={**ordinary, "Idempotency-Key": "ordinary-try"},
            json={"name": "Denied", "email": prospective["email"]},
        ).status_code
        == 403
    )

    redirect = client.get("/ops", follow_redirects=False)
    assert redirect.headers["location"] == "/ops/tenants"
    login = client.get("/ops")
    assert login.url.path == "/account/login"
    assert hidden(login, "next") == "ops"
    rejected = client.post(
        "/account/login", data={**credentials(prospective["email"]), "csrf": hidden(login, "csrf"), "next": "ops"}
    )
    assert rejected.status_code == 403
    assert "开通并邀请" not in rejected.text

    login = client.get("/account/login?next=ops")
    logged = client.post(
        "/account/login", data={**credentials(account["email"]), "csrf": hidden(login, "csrf"), "next": "ops"}
    )
    assert logged.status_code == 200
    assert logged.url.path == "/ops/tenants"
    fields = {
        "name": "甲企业",
        "email": prospective["email"],
        "csrf": hidden(logged, "csrf"),
        "key": hidden(logged, "key"),
    }
    assert client.post("/ops/tenants", data={**fields, "csrf": "bad"}).status_code == 403
    detail = client.post("/ops/tenants", data=fields)
    assert detail.status_code == 200, detail.text
    assert "甲企业" in detail.text and "待接受" in detail.text
    assert client.post("/ops/tenants", data=fields).url.path == detail.url.path
    assert len(console_mail) == 1
    invitation = client.get(f"/api/v1{detail.url.path}", headers=headers).json()["first_admin_invitation"]
    assert invitation["role"] == "admin" and invitation["delivery"] == "sent"
    assert console_mail[0][0] == prospective["email"]
    code = re.search(r"Invitation code: ([A-Za-z0-9_-]{43})", console_mail[0][1]).group(1)
    response = client.post(f"/api/v1/invitations/{invitation['id']}/accept", json={"code": code}, headers=ordinary)
    assert response.status_code == 200
    context = client.get("/api/v1/context", headers=ordinary).json()
    assert context["personal_workspace_id"] == prospective["personal_workspace_id"]
    assert context["memberships"][0]["role"] == "admin"
    assert context["platform_permissions"] == []
    assert "已接受" in client.get(detail.url.path).text
    assert "甲企业" in client.get("/ops/tenants?q=甲").text
    assert "甲企业" not in client.get("/ops/tenants?q=乙").text
    with auth.sessions() as db:
        assert len(db.scalars(select(Tenant)).all()) == 1
        actions = set(db.scalars(select(AuditEvent.action)))
        assert actions == {"platform.operator_initialized", "tenant.created", "invitation.created", "membership.joined"}


def test_concurrent_opening_returns_one_tenant_and_sends_one_invite(auth_client, operator, console_mail):
    client = auth_client
    auth, _, headers = operator
    path = "/api/v1/ops/tenants"
    body = {"name": "甲企业", "email": "first-admin@example.com"}
    barrier = Barrier(2)

    def create(_):
        barrier.wait(timeout=10)
        return client.post(path, json=body, headers={**headers, "Idempotency-Key": "provision-alpha"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(create, range(2)))
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    assert first.json()["id"] == second.json()["id"]
    assert len(console_mail) == 1
    changed = client.post(
        path, json={**body, "name": "乙企业"}, headers={**headers, "Idempotency-Key": "provision-alpha"}
    )
    assert changed.status_code == 409
    with auth.sessions() as db:
        assert len(db.scalars(select(Tenant)).all()) == 1
