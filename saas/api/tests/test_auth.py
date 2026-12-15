from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import URL

from saas_api.app import create_app
from saas_api.auth.service import digest
from saas_api.database import database_engine

PASSWORD = "correct horse battery staple"
EMAIL = "employee@example.com"
AUTH = "/auth"


@pytest.fixture
def auth_client(empty_database: URL):
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    with TestClient(create_app()) as client:
        yield client


def credentials(email: str = EMAIL, password: str = PASSWORD) -> dict[str, str]:
    return {"email": email, "password": password}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


def login(client: TestClient) -> dict:
    response = client.post(f"{AUTH}/login", json=credentials())
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def test_concurrent_registration_creates_one_account_and_workspace(auth_client, empty_database):
    alternate = "  EMPLOYEE@example.com  "
    barrier = Barrier(2)

    def register(email: str):
        barrier.wait(timeout=10)
        return auth_client.post(f"{AUTH}/register", json=credentials(email))

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(register, (EMAIL, alternate)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    account = next(response.json() for response in responses if response.status_code == 201)
    error(next(response for response in responses if response.status_code == 409), 409, "email_already_registered")
    assert account["email"] == EMAIL
    tokens = login(auth_client)
    me = auth_client.get(f"{AUTH}/me", headers=bearer(tokens["access_token"]))
    assert me.status_code == 200
    assert me.json() == account
    with database_engine(empty_database).connect() as db:
        row = db.execute(text(
            "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM personal_workspaces), "
            "(SELECT password_hash FROM password_identities), (SELECT access_digest FROM auth_sessions), "
            "(SELECT digest FROM auth_refresh_tokens)"
        )).one()
        assert row[:2] == (1, 1)
        assert row[2].startswith("$argon2id$")
        assert row[3:] == (digest(tokens["access_token"]), digest(tokens["refresh_token"]))


def test_login_errors_have_the_same_response_and_persisted_rate_limit(auth_client, empty_database):
    assert auth_client.post(f"{AUTH}/register", json=credentials()).status_code == 201
    for address in (EMAIL, "unknown@example.com"):
        response = auth_client.post(f"{AUTH}/login", json=credentials(address, "bad password"))
        error(response, 401, "invalid_credentials")
    for _ in range(4):
        error(auth_client.post(f"{AUTH}/login", json=credentials(password="bad password")), 401, "invalid_credentials")
    # The limit survives a new app process because it lives in the database.
    with TestClient(create_app()) as restarted:
        busy = restarted.post(f"{AUTH}/login", json=credentials())
        error(busy, 429, "rate_limited")
        assert 0 < int(busy.headers["Retry-After"]) <= 60
        with database_engine(empty_database).begin() as db:
            db.execute(text("UPDATE auth_rate_limits SET expires_at = now() - interval '1 second'"))
        login(restarted)


def test_expired_access_can_refresh_but_expired_session_cannot(auth_client, empty_database):
    assert auth_client.post(f"{AUTH}/register", json=credentials()).status_code == 201
    initial = login(auth_client)
    with database_engine(empty_database).begin() as db:
        db.execute(text("UPDATE auth_sessions SET access_expires_at = now() - interval '1 second'"))
    error(auth_client.get(f"{AUTH}/me", headers=bearer(initial["access_token"])), 401, "access_expired")
    rotated = auth_client.post(f"{AUTH}/refresh", json={"refresh_token": initial["refresh_token"]})
    assert rotated.status_code == 200
    replacement = rotated.json()
    assert replacement["session_expires_at"] == initial["session_expires_at"]
    assert replacement["access_token"] != initial["access_token"]
    assert replacement["refresh_token"] != initial["refresh_token"]
    error(auth_client.get(f"{AUTH}/me", headers=bearer(initial["access_token"])), 401, "invalid_token")
    with database_engine(empty_database).begin() as db:
        db.execute(text("UPDATE auth_sessions SET expires_at = now() - interval '1 second'"))
    error(auth_client.get(f"{AUTH}/me", headers=bearer(replacement["access_token"])), 401, "session_expired")
    error(auth_client.post(f"{AUTH}/refresh", json={"refresh_token": replacement["refresh_token"]}), 401, "session_expired")


def test_concurrent_refresh_replay_revokes_only_that_session(auth_client, empty_database):
    assert auth_client.post(f"{AUTH}/register", json=credentials()).status_code == 201
    original = login(auth_client)
    other = login(auth_client)
    barrier = Barrier(2)

    def refresh():
        barrier.wait(timeout=10)
        return auth_client.post(f"{AUTH}/refresh", json={"refresh_token": original["refresh_token"]})

    with ThreadPoolExecutor(2) as pool:
        pending = [pool.submit(refresh), pool.submit(refresh)]
        responses = [job.result() for job in pending]
    assert sorted(response.status_code for response in responses) == [200, 401]
    error(next(response for response in responses if response.status_code == 401), 401, "refresh_replayed")
    replacement = next(response.json() for response in responses if response.status_code == 200)
    error(auth_client.get(f"{AUTH}/me", headers=bearer(replacement["access_token"])), 401, "session_revoked")
    error(auth_client.post(f"{AUTH}/refresh", json={"refresh_token": replacement["refresh_token"]}), 401, "session_revoked")
    assert auth_client.get(f"{AUTH}/me", headers=bearer(other["access_token"])).status_code == 200
    with database_engine(empty_database).connect() as db:
        assert db.scalar(text("SELECT revocation_reason FROM auth_sessions WHERE revoked_at IS NOT NULL")) == "refresh_replay"


def test_logout_revokes_access_and_refresh_tokens(auth_client, empty_database):
    assert auth_client.post(f"{AUTH}/register", json=credentials()).status_code == 201
    tokens = login(auth_client)
    access = bearer(tokens["access_token"])
    with database_engine(empty_database).begin() as db:
        db.execute(text("UPDATE auth_sessions SET access_expires_at = now()"))
    logged_out = auth_client.post(f"{AUTH}/logout", headers=access)
    assert logged_out.status_code == 204
    assert not logged_out.content
    error(auth_client.get(f"{AUTH}/me", headers=access), 401, "session_revoked")
    error(auth_client.post(f"{AUTH}/logout", headers=access), 401, "session_revoked")
    error(auth_client.post(f"{AUTH}/refresh", json={"refresh_token": tokens["refresh_token"]}), 401, "session_revoked")
    with database_engine(empty_database).connect() as db:
        assert db.scalar(text("SELECT revocation_reason FROM auth_sessions")) == "logout"


def test_input_validation_and_missing_bearer_have_safe_responses(auth_client):
    bad_password = "short"
    invalid = auth_client.post(f"{AUTH}/register", json=credentials(password=bad_password))
    error(invalid, 422, "invalid_request")
    assert bad_password not in invalid.text
    error(auth_client.get(f"{AUTH}/me"), 401, "invalid_token")
    error(auth_client.get(f"{AUTH}/me", headers=bearer("!" * 43)), 401, "invalid_token")
