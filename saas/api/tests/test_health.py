import socket
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL

from saas_api.app import create_app
from saas_api.database import database_engine

API_DIR = Path(__file__).resolve().parents[1]


def assert_not_ready(client: TestClient) -> None:
    assert client.get("/health/live").status_code == 200
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "error": {"code": "not_ready", "message": "Service is not ready"},
        "request_id": response.headers["X-Request-ID"],
    }


def test_empty_database_migrates_and_rechecks_revision(empty_database: URL):
    config = Config(str(API_DIR / "alembic.ini"))
    head = ScriptDirectory.from_config(config).get_current_head()
    engine = database_engine(empty_database)
    with TestClient(create_app()) as client:
        assert inspect(engine).get_table_names() == []
        assert_not_ready(client)

        command.upgrade(config, "0001_user_ids")
        assert_not_ready(client)
        with engine.begin() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0001_user_ids"
            user_id = uuid4()
            created_at = connection.scalar(
                text("INSERT INTO users (id) VALUES (:id) RETURNING created_at"),
                {"id": user_id},
            )
            assert created_at is not None

        command.upgrade(config, "0020_refund_review")
        with engine.begin() as connection:
            connection.execute(text(
                "INSERT INTO model_rates (id, model_id, revision, input_points, output_points, created_at) "
                "SELECT gen_random_uuid(), id, revision, 1, 2, '2025-01-03T08:30:00+08:00' "
                "FROM platform_models WHERE is_default"
            ))
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        command.check(config)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == head
            assert connection.scalar(text("SELECT id FROM users")) == user_id
            assert connection.scalar(text("SELECT effective_at = created_at FROM model_rates"))

        response = client.get("/health/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready"}

        with engine.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num = '0001_user_ids'"))
        assert_not_ready(client)
        with engine.begin() as connection:
            connection.execute(text("UPDATE alembic_version SET version_num = :head"), {"head": head})
        assert client.get("/health/ready").status_code == 200


def test_unavailable_database_does_not_affect_liveness(monkeypatch: pytest.MonkeyPatch):
    with socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        port = unavailable.getsockname()[1]
        monkeypatch.setenv(
            "SAAS_DATABASE_URL",
            f"postgresql+psycopg://test:example-secret@127.0.0.1:{port}/unavailable",
        )
        with TestClient(create_app()) as client:
            assert_not_ready(client)


def test_requests_receive_unique_ids_and_standard_http_errors(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "SAAS_DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1/unused"
    )
    with TestClient(create_app()) as client:
        live = client.get("/health/live", headers={"X-Request-ID": "arbitrary-client-value"})
        assert live.json() == {"status": "live"}
        assert UUID(live.headers["X-Request-ID"]).version == 4

        missing = client.get("/missing")
        assert missing.status_code == 404
        assert missing.headers["X-Request-ID"] != live.headers["X-Request-ID"]
        assert missing.json() == {
            "error": {"code": "not_found", "message": "Not Found"},
            "request_id": missing.headers["X-Request-ID"],
        }
        unsupported = client.post("/health/live")
        assert unsupported.status_code == 405
        assert unsupported.headers["Allow"] == "GET"
