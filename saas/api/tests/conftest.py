import base64
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from saas_api.app import create_app
from saas_api.auth.recovery import RecoveryMail
from saas_api.database import database_engine
from saas_api.organizations.models import Department, MemberDepartment, Membership, PlatformRole, Tenant


@pytest.fixture
def empty_database(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SAAS_DATA_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("SAAS_RELEASE_KEY", base64.b64encode(os.urandom(32)).decode())
    monkeypatch.delenv("SAAS_RELEASE_PUBLIC_KEYS", raising=False)
    value = os.environ.get("SAAS_TEST_DATABASE_URL")
    if not value:
        pytest.fail("Set SAAS_TEST_DATABASE_URL to the dedicated PostgreSQL test server.")
    admin_url = make_url(value)
    database_name = f"test_{uuid4().hex}"
    url = admin_url.set(database=database_name)
    identifier = sql.Identifier(database_name)
    with psycopg.connect(
        admin_url.set(drivername="postgresql").render_as_string(hide_password=False),
        autocommit=True,
        connect_timeout=5,
    ) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            monkeypatch.setenv("SAAS_DATABASE_URL", url.render_as_string(hide_password=False))
            yield url
        finally:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))


@pytest.fixture
def auth_client(empty_database: URL):
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    with TestClient(create_app()) as client:
        yield client


@pytest.fixture
def organization(auth_client, empty_database):
    from test_auth import credentials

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


@pytest.fixture
def mailbox(monkeypatch):
    messages = []
    monkeypatch.setenv("SAAS_SMTP_HOST", "smtp.example.test")
    monkeypatch.setattr(RecoveryMail, "deliver", lambda self, to, subject, body: messages.append((to, subject, body)))
    return messages
