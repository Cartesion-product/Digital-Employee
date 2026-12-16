import base64
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url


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
