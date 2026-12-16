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


def test_sign_in_methods_are_shared_and_email_only(browser):
    assert browser.get("/").headers["location"] == "/account"
    invalid = browser.get("/oauth/authorize")
    assert invalid.status_code == 400 and "无法发起授权" in invalid.text
    assert 'href="/account/login"' not in invalid.text
    assert browser.get("/account").headers["location"] == "/account/login"
    for response in (browser.get("/account/login"), start_flow(browser)):
        assert response.status_code == 200
        assert 'lang="zh-CN"' in response.text and "Zeroth AI" in response.text
        assert '<script' not in response.text
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'none'" in policy and "script-src" not in policy
        assert 'value="email" checked' in response.text and "短信服务暂未开通" in response.text
        assert 'disabled>发送验证码' in response.text
        providers = re.findall(r'<button type="button" disabled>\s*<svg.*?</svg>(\S+)', response.text, re.DOTALL)
        assert providers == ["GitHub", "微信", "QQ"]
        assert 'name="phone"' not in response.text
    for asset in ("grain.webp", "halftone.webp"):
        assert browser.get("/account/" + asset).headers["content-type"] == "image/webp"


def test_operator_login_retry_preserves_only_the_email_and_destination(browser):
    register(browser)
    failed = post(browser, "/account/login", email=EMAIL, password="wrong password", next="ops")
    assert failed.status_code == 401
    assert "邮箱或密码错误" in failed.text and EMAIL in failed.text
    assert "wrong password" not in failed.text and 'name="next" type="hidden" value="ops"' in failed.text
    signed_in = post(browser, "/account/login", email=EMAIL, password=PASSWORD, next="ops")
    assert signed_in.headers["location"] == "/ops/tenants"
    assert browser.get("/ops/tenants").status_code == 403
    account = browser.get("/account")
    assert "账号设置" in account.text and "显示设置" in account.text
    assert '<a href="/ops' not in account.text
    script = re.search(r"<script>(.+?)</script>", account.text, re.DOTALL)[1]
    checksum = base64.b64encode(sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{checksum}'" in account.headers["Content-Security-Policy"]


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
    monkeypatch.setattr(RecoveryMail, "send", lambda _, recipient, token, **_options: delivered.append((recipient, token)))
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


def test_desktop_form_retries_validation_and_credentials_inside_same_flow(browser):
    register(browser)
    route = action(start_flow(browser))

    invalid = post(browser, route, email='wrong"<address', password="never echo this secret")
    assert invalid.status_code == 422
    assert f'action="{route}"' in invalid.text
    assert f'action="{route}/cancel"' in invalid.text
    assert "wrong&quot;&lt;address" in invalid.text
    assert "never echo this secret" not in invalid.text
    assert 'href="/account/login"' not in invalid.text

    wrong = post(browser, route, email=EMAIL, password="incorrect password")
    assert wrong.status_code == 401
    assert f'action="{route}"' in wrong.text
    assert "incorrect password" not in wrong.text
    authorized = callback(post(browser, route, email=EMAIL, password=PASSWORD))
    assert authorized["state"] == [STATE]
    assert exchange(browser, authorized["code"][0]).status_code == 200


def test_authorization_error_can_cancel_or_restart_after_expiry(browser, empty_database):
    route = action(start_flow(browser))
    failed = post(browser, route, email="bad", password=PASSWORD)
    assert f'action="{route}/cancel"' in failed.text
    assert callback(post(browser, route + "/cancel")) == {"error": ["access_denied"], "state": [STATE]}
    finished = post(browser, route, email=EMAIL, password=PASSWORD)
    assert finished.status_code == 400
    assert "在桌面客户端重新发起" in finished.text
    assert f'action="{route}"' not in finished.text

    route = action(start_flow(browser))
    with database_engine(empty_database).begin() as db:
        db.execute(text("UPDATE desktop_authorizations SET expires_at = now() - interval '1 minute'"))
    expired = browser.get(route)
    assert expired.status_code == 400
    assert "在桌面客户端重新发起" in expired.text
    assert 'href="/account/login"' not in expired.text


def test_registration_from_authorization_returns_to_the_original_flow(browser):
    route = action(start_flow(browser))
    registration = browser.get("/account/register", params={"desktop_flow": route.rsplit("/", 1)[-1]})
    assert registration.status_code == 200
    response = post(browser, "/account/register", email=EMAIL, password=PASSWORD,
                    desktop_flow=route.rsplit("/", 1)[-1])
    assert response.status_code == 200
    assert f'href="{route}"' in response.text
    resumed = browser.get(route)
    assert action(resumed) == route
    authorized = callback(post(browser, route, email=EMAIL, password=PASSWORD))
    assert exchange(browser, authorized["code"][0]).status_code == 200
