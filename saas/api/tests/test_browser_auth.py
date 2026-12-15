import base64
import re
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from saas_api.app import create_app
from saas_api.auth.recovery import RecoveryMail
from saas_api.database import database_engine

EMAIL = "employee@example.com"
PASSWORD = "correct horse battery staple"
CALLBACK = "http://127.0.0.1:18765/auth/callback"
VERIFIER = "v" * 43
STATE = "s" * 32
CHALLENGE = base64.urlsafe_b64encode(sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


@pytest.fixture
def browser(empty_database, monkeypatch):
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    monkeypatch.setenv("SAAS_SMTP_HOST", "mail.test")
    with TestClient(create_app(), follow_redirects=False) as client:
        yield client


def post(client, route, **values):
    return client.post(route, data={"csrf": client.cookies["hermes_browser"], **values})


def register(client):
    assert client.get("/account/register").status_code == 200
    assert post(client, "/account/register", email=EMAIL, password=PASSWORD).status_code == 303


def start_flow(client, **overrides):
    params = {
        "client_id": "hermes-desktop", "redirect_uri": CALLBACK, "state": STATE,
        "code_challenge": CHALLENGE, "code_challenge_method": "S256", **overrides,
    }
    return client.get("/oauth/authorize", params=params)


def action(response):
    assert response.status_code == 200, response.text
    return re.search(r'action="(/oauth/authorize/[^"]+)"', response.text)[1]


def callback(response):
    assert response.status_code == 200, response.text
    url = re.search(r'href="(http://127\.0\.0\.1:[^"]+)"', response.text)[1]
    return parse_qs(urlsplit(url.replace("&amp;", "&")).query)


def exchange(client, code, **overrides):
    return client.post("/auth/desktop/token", json={
        "client_id": "hermes-desktop", "redirect_uri": CALLBACK, "code_verifier": VERIFIER,
        "code": code, **overrides,
    })


def test_web_registration_login_and_logout_use_cookie(browser):
    register(browser)
    assert browser.get("/account/style.css").status_code == 200
    assert browser.post("/account/login", data={"email": EMAIL, "password": PASSWORD}).status_code == 403
    signed_in = post(browser, "/account/login", email=EMAIL, password=PASSWORD)
    assert signed_in.status_code == 303
    assert "HttpOnly" in signed_in.headers["set-cookie"]
    assert EMAIL in browser.get("/account").text
    token = browser.cookies["hermes_web"]
    assert browser.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert post(browser, "/account/logout").status_code == 200
    assert browser.get("/account").status_code == 303


def test_desktop_code_proof_callback_and_replay(browser):
    register(browser)
    assert start_flow(browser, redirect_uri="https://example.com/auth/callback").status_code == 400
    assert start_flow(browser, code_challenge_method="plain").status_code == 400
    route = action(start_flow(browser))
    authorized = callback(post(browser, route, email=EMAIL, password=PASSWORD))
    assert authorized["state"] == [STATE]
    code = authorized["code"][0]
    assert "hermes_web" not in browser.cookies
    assert exchange(browser, code, code_verifier="x" * 43).status_code == 400
    assert exchange(browser, code, redirect_uri=CALLBACK.replace("18765", "18766")).status_code == 400
    result = exchange(browser, code)
    assert result.status_code == 200, result.text
    token = result.json()["access_token"]
    assert browser.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["email"] == EMAIL
    assert exchange(browser, code).status_code == 400


def test_cancelled_flow_cannot_authorize(browser):
    register(browser)
    route = action(start_flow(browser))
    cancelled = callback(post(browser, route + "/cancel"))
    assert cancelled == {"error": ["access_denied"], "state": [STATE]}
    assert post(browser, route, email=EMAIL, password=PASSWORD).status_code == 400


def test_password_reset_expiry_replay_and_revocation(browser, empty_database, monkeypatch):
    register(browser)
    delivered = []
    monkeypatch.setattr(RecoveryMail, "send", lambda _, recipient, token: delivered.append((recipient, token)))
    assert post(browser, "/account/login", email=EMAIL, password=PASSWORD).status_code == 303
    post(browser, "/account/recover", email="unknown@example.com")
    assert not delivered
    assert post(browser, "/account/recover", email=EMAIL).status_code == 200
    assert delivered[0][0] == EMAIL
    expired = delivered[0][1]
    with database_engine(empty_database).begin() as db:
        db.execute(text("UPDATE password_resets SET expires_at = now() - interval '1 minute'"))
    assert post(browser, "/account/reset", token=expired, password="A new long password").status_code == 400
    assert post(browser, "/account/recover", email=EMAIL).status_code == 200
    current = delivered[1][1]
    assert browser.get("/account/reset", params={"token": current}).status_code == 200
    assert post(browser, "/account/reset", token=current, password="A new long password").status_code == 200
    assert post(browser, "/account/reset", token=current, password="Another long password").status_code == 400
    assert browser.get("/account").status_code == 303
    assert post(browser, "/account/login", email=EMAIL, password=PASSWORD).status_code == 401
    assert post(browser, "/account/login", email=EMAIL, password="A new long password").status_code == 303
