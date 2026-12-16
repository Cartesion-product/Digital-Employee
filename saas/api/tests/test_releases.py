import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from os import urandom
from pathlib import Path
from uuid import UUID
from zipfile import ZipFile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import select
from sqlalchemy.orm import Session

from saas_api.errors import ApiError
from saas_api.organizations import packages
from saas_api.organizations.models import AuditEvent, Tenant
from saas_api.organizations.resource_models import Release, ReleaseDepartment
from saas_api.organizations.resources import Library
from test_auth import error
from test_enterprise_members import web_login
from test_invitations import hidden, signed_in
from test_resources import MCP, SKILL, create

FIRST = {"version": 1, "revision": 1, "changes": "首次发布"}


@pytest.fixture
def draft(auth_client, organization):
    _, _, alpha, _, sales, _, _ = organization
    admin = signed_in(auth_client, "admin@example.com")
    api = f"/api/v1/tenants/{alpha}"
    skill = create(auth_client, admin, api + "/skills", SKILL)
    connector = create(auth_client, admin, api + "/connectors", {**MCP, "tools": ["customer.read", "customer.write"]})
    agent = dict(name="客户跟进助手", role="销售助理", steps="整理记录", departments=[str(sales)],
                 skills=[skill["version_id"]], model_preference="deepseek-v4.1-flash",
                 tools=[dict(version_id=connector["version_id"], tool="customer.read")])
    path = api + "/agents/" + create(auth_client, admin, api + "/agents", agent)["id"]
    return api, {**admin, "Idempotency-Key": "publish-1"}, path, agent, skill, connector


def test_signed_snapshot_and_concurrent_publication(auth_client, organization, draft, monkeypatch):
    client = auth_client
    api, admin, path, body, skill, _ = draft
    staff = signed_in(client, "employee@example.com")
    url = path + "/releases"
    assert client.post(url, headers={**staff, "Idempotency-Key": "x"}, json=FIRST).status_code == 403
    assert client.get(api + "/releases", headers=staff).status_code == 403
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(url, headers=admin, json=FIRST), range(2)))
    assert [r.status_code for r in responses] == [201, 201]
    first = responses[0].json()
    assert first == responses[1].json()
    error(client.post(url, headers=admin, json={**FIRST, "changes": "改动"}), 409, "idempotency_conflict")
    next_key = {**admin, "Idempotency-Key": "publish-2"}
    error(client.post(url, headers=next_key, json=FIRST), 409, "release_changed")
    endpoint = api + "/releases/" + first["id"]
    manifest = client.get(endpoint + "/manifest", headers=staff).json()
    params = {"department_id": body["departments"][0], "include_manifest": True}
    desktop = client.get(api + "/catalog", headers=staff, params=params).json()
    assert desktop["items"] == [{**first, "manifest": manifest}]
    params["department_id"] = first["id"]
    assert client.get(api + "/catalog", headers=staff, params=params).json()["items"] == []
    for action in ("/manifest", "/download"):
        assert client.get(endpoint + action, headers=staff, params=params).status_code == 404
    assert manifest["skills"][0]["version_id"] == skill["version_id"]
    assert manifest["connectors"][0]["tools"] == ["customer.read"]
    assert "example.com" not in json.dumps({k: v for k, v in manifest.items() if k != "connectors"})
    public = client.get(api + "/release-keys", headers=staff).json()[manifest["key_id"]]
    signature = base64.b64decode(manifest.pop("signature"))
    Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(
        signature, json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    )
    content = client.get(endpoint + "/download", headers=staff)
    assert "no-store" in content.headers["Cache-Control"]
    assert sha256(content.content).hexdigest() == first["sha256"] == manifest["sha256"]
    with ZipFile(BytesIO(content.content)) as archive:
        entry = f'skills/{skill["id"]}/SKILL.md'
        assert archive.namelist() == ["SOUL.md", "TASKS.md", entry]
        assert archive.read(entry).decode() == "整理联系人"
        assert archive.read("SOUL.md").decode() == body["role"]
        for file in manifest["files"]:
            data = archive.read(file["path"])
            assert len(data) == file["bytes"] and sha256(data).hexdigest() == file["sha256"]
    assert client.patch(path, headers=admin, json={"revision": 1, "definition": {**body, "role": "新角色"}}).is_success
    assert client.patch(api + "/skills/" + skill["id"], headers=admin, json={
        "revision": 1, "definition": {**SKILL, "version": "2", "files": {"SKILL.md": "新技能"}}
    }).is_success
    error(client.post(url, headers=next_key, json={**FIRST, "version": 2}), 409, "resource_changed")
    create(client, admin, url, dict(version=2, revision=2, changes="角色调整"))
    assert client.get(endpoint + "/download", headers=staff).content == content.content
    history = client.get(api + "/releases", headers=admin, params={"template_id": first["template_id"]}).json()
    assert [r["version"] for r in history["items"]] == [2, 1]
    assert history["items"][0]["publisher"] == "admin@example.com"
    page = client.get(api + "/catalog?limit=1", headers=staff).json()
    assert page["items"][0]["version"] == 2 and "publisher" not in page["items"][0]
    assert client.get(api + "/catalog?cursor=" + page["next_cursor"], headers=staff).json()["items"] == [first]
    monkeypatch.setenv("SAAS_RELEASE_KEY", base64.b64encode(urandom(32)).decode())
    error(client.get(endpoint + "/download", headers=staff), 503, "release_integrity")
    monkeypatch.setenv("SAAS_RELEASE_PUBLIC_KEYS", public)
    assert client.get(endpoint + "/download", headers=staff).content == content.content


def test_department_transfer_other_tenant_suspension_and_withdrawal(auth_client, organization, draft):
    client = auth_client
    engine, _, alpha, beta, sales, finance, member = organization
    api, admin, path, *_ = draft
    staff = signed_in(client, "employee@example.com")
    other = signed_in(client, "other@example.com")
    first = create(client, admin, path + "/releases", FIRST)
    endpoint = api + "/releases/" + first["id"]
    assert client.get(api + "/catalog", headers=staff).json()["items"] == [first]
    for suffix in ("/download", "/manifest"):
        for target in (endpoint, endpoint.replace(str(alpha), str(beta))):
            assert client.get(target + suffix, headers=other).status_code == 404
    assert client.post(endpoint + "/withdraw", headers=staff).status_code == 403
    departments = client.get(api + "/departments", headers=admin).json()["departments"]
    assert next(d for d in departments if d["id"] == str(sales))["published_agent_count"] == 1
    error(client.patch(api + f"/departments/{sales}", headers=admin, json={"active": False}),
          409, "department_has_releases")

    def inaccessible():
        assert client.get(api + "/catalog", headers=staff).json()["items"] == []
        for suffix in ("/download", "/manifest"):
            error(client.get(endpoint + suffix, headers=staff), 404, "release_not_found")

    def transfer(dept):
        assert client.patch(api + f"/members/{member}", headers=admin, json={"department_ids": [str(dept)]}).is_success

    transfer(finance)
    inaccessible()
    transfer(sales)
    assert client.get(endpoint + "/download", headers=staff).is_success
    with Session(engine) as db, db.begin():
        db.get(Tenant, alpha).status = "suspended"
    assert client.get(endpoint + "/download", headers=staff).status_code == 403
    with Session(engine) as db, db.begin():
        db.get(Tenant, alpha).status = "active"
    result = client.post(endpoint + "/withdraw", headers=admin).json()
    assert result["withdrawn_at"] and client.post(endpoint + "/withdraw", headers=admin).json() == result
    inaccessible()
    with Session(engine) as db:
        actions = db.scalars(select(AuditEvent.action).where(AuditEvent.object_id == UUID(first["id"]))).all()
        assert sorted(actions) == ["release.downloaded", "release.published", "release.withdrawn"]


def test_publish_failure_rolls_back_blob_grants_and_audit(auth_client, organization, draft, monkeypatch):
    engine = organization[0]
    _, admin, path, *_ = draft

    def publish(body=FIRST):
        return auth_client.post(path + "/releases", headers=admin, json=body)

    error(publish({**FIRST, "changes": "password=example"}), 422, "secret_detected")
    with monkeypatch.context() as mp:
        mp.setenv("SAAS_RELEASE_KEY", "invalid")
        error(publish(), 503, "vault_unavailable")
    original = Library.record

    def fail_at_commit(self, action, target):
        original(self, action, target)
        self.db.flush()
        raise ApiError(503, "simulated_failure", "fail")

    with monkeypatch.context() as mp:
        mp.setattr(Library, "record", fail_at_commit)
        error(publish(), 503, "simulated_failure")
    with Session(engine) as db:
        assert not db.scalar(select(Release))
        assert not db.scalar(select(ReleaseDepartment))
        assert not db.scalar(select(AuditEvent).where(AuditEvent.action == "release.published"))
    assert publish().status_code == 201


def test_corrupt_archive_manifest_and_revoked_dependency(auth_client, organization, draft):
    engine = organization[0]
    client = auth_client
    api, admin, path, _, skill, connector = draft
    first = create(client, admin, path + "/releases", FIRST)
    endpoint = api + "/releases/" + first["id"]
    with Session(engine) as db, db.begin():
        row = db.get(Release, UUID(first["id"]))
        original, manifest = row.archive, row.manifest
        row.archive = original + b"changed"
    error(client.get(endpoint + "/download", headers=admin), 503, "release_integrity")
    with Session(engine) as db, db.begin():
        row = db.get(Release, UUID(first["id"]))
        row.archive = original
        row.manifest = {**manifest, "name": "modified"}
    error(client.get(endpoint + "/manifest", headers=admin), 503, "release_integrity")
    with Session(engine) as db, db.begin():
        db.get(Release, UUID(first["id"])).manifest = manifest
    conn = api + "/connectors/" + connector["id"]
    assert client.patch(conn, headers=admin, json={"revision": 1, "definition": {**MCP, "tools": ["other"]}}).is_success
    assert not client.get(api + "/catalog", headers=admin).json()["items"]
    error(client.get(endpoint + "/download", headers=admin), 404, "release_not_found")
    error(client.post(path + "/releases", headers={**admin, "Idempotency-Key": "new"}, json={**FIRST, "version": 2}),
          422, "tool_denied")
    assert client.patch(conn, headers={**admin, "Idempotency-Key": "restore"},
                        json={"revision": 2, "definition": MCP}).is_success
    assert client.get(endpoint + "/download", headers=admin).is_success
    assert client.post(api + "/skills/" + skill["id"] + "/disable", headers=admin, json={"revision": 1}).is_success
    error(client.get(endpoint + "/download", headers=admin), 404, "release_not_found")


def test_web_confirm_publish_scope_download_and_withdraw(auth_client, organization, draft):
    client = auth_client
    _, _, alpha, _, sales, _, _ = organization
    api, _, path, *_ = draft
    root = f"/enterprise/{alpha}"
    catalog = f"/catalog/{alpha}"
    editor = path.replace(api, root)
    web_login(client, "admin@example.com")
    page = client.get(editor)
    preview = client.post(editor + "/preview", data={"csrf": hidden(page, "csrf"), "revision": "1"})
    fields = {name: hidden(preview, name) for name in ("csrf", "revision", "key", "version")}
    assert "确认发布 v1" in preview.text and "新增工具" in preview.text
    fields["changes"] = "销售部试用"
    url = editor + "/releases"
    assert client.post(url, data=fields).status_code == 422
    fields["confirm"] = "yes"
    assert client.post(url, data={**fields, "csrf": "bad"}).status_code == 403
    page = client.post(url, data=fields)
    assert page.is_success and "确认撤回 v1" in page.text and "销售部试用" in page.text
    assert client.post(url, data=fields).url == page.url
    release_id = str(page.url).split("/")[-1]
    history = root + f"/releases?department_id={sales}"
    assert history in client.get(root + "/departments").text
    assert "客户跟进助手 · v1" in client.get(history).text
    account = web_login(client, "employee@example.com")
    assert catalog in account.text
    assert client.get(root + "/releases").status_code == 403
    assert "客户跟进助手 · v1" in client.get(catalog).text
    detail = client.get(catalog + "/" + release_id)
    download = catalog + f"/{release_id}/download"
    manifest = client.get(catalog + f"/{release_id}/manifest")
    assert manifest.json()["release_id"] == release_id and ".manifest.json" in manifest.headers["content-disposition"]
    assert download in detail.text and "admin@example.com" not in detail.text
    assert client.get(download).content.startswith(b"PK")
    revoke = str(page.url) + "/withdraw"
    assert client.post(revoke, data={"csrf": client.cookies["hermes_browser"], "confirm": "yes"}).status_code == 403
    web_login(client, "admin@example.com")
    assert client.post(revoke, data={"csrf": "bad", "confirm": "yes"}).status_code == 403
    withdrawn = client.post(revoke, data={"csrf": client.cookies["hermes_browser"], "confirm": "yes"})
    assert "已撤回" in withdrawn.text and "确认撤回" not in withdrawn.text
    assert "暂无可下载" in client.get(catalog).text
    failure = client.get(download)
    assert failure.status_code == 404 and "返回助手目录" in failure.text


def test_shared_release_v1_vectors():
    path = Path(__file__).parents[2] / "docs" / "fixtures" / "release-v1.json"
    vector = json.loads(path.read_text(encoding="utf-8"))
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(vector["public_key"]))
    keys = {packages.key_id(key): key}
    payload = base64.b64decode(vector["zip_base64"])
    packages.verify(vector["manifest"], payload, keys)
    for invalid in vector["invalid"]:
        with pytest.raises(ApiError, match="校验失败"):
            packages.verify({**vector["manifest"], **invalid["override"]}, payload, keys)


def test_private_file_and_stale_member_cannot_publish_or_download(auth_client, organization, draft):
    _, _, _, _, _, _, member = organization
    api, admin, path, *_ = draft
    private_files: dict[str, str] = {"SKILL.md": "整理联系人", "MEMORY.md": "禁止发布的文件"}
    private = {**SKILL, "name": "资料", "manifest": list(private_files), "files": private_files}
    error(auth_client.post(api + "/skills", headers=admin, json=private), 422, "private_file")
    staff = signed_in(auth_client, "employee@example.com")
    row = create(auth_client, admin, path + "/releases", FIRST)
    assert auth_client.patch(api + f"/members/{member}", headers=admin, json={"status": "removed"}).is_success
    assert auth_client.get(api + "/catalog", headers=staff).status_code == 404
    assert auth_client.get(api + "/releases/" + row["id"] + "/download", headers=staff).status_code == 404


def test_release_pages_follow_creation_order_when_ids_do_not(auth_client, organization, draft):
    engine, _, alpha, _, _, _, _ = organization
    api, admin, path, *_ = draft
    staff = signed_in(auth_client, "employee@example.com")
    for version in range(1, 4):
        create(auth_client, admin, path + "/releases", {**FIRST, "version": version})

    created = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(engine) as db, db.begin():
        rows = db.scalars(select(Release).where(Release.tenant_id == alpha)).all()
        for row in rows:
            row.created_at = created + timedelta(minutes=row.version)

    def collect(url, headers):
        items = []
        cursor = None
        while True:
            params = {"limit": 1}
            if cursor:
                params["cursor"] = str(cursor)
            page = auth_client.get(url, headers=headers, params=params).json()
            items.extend(page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                return items
            assert len(items) < 4

    history_url = api + "/releases"
    catalog_url = api + "/catalog"
    expected_history = auth_client.get(history_url, headers=admin, params={"limit": 100}).json()["items"]
    expected_catalog = auth_client.get(catalog_url, headers=staff, params={"limit": 100}).json()["items"]
    assert [item["version"] for item in expected_history] == [3, 2, 1]
    assert [item["version"] for item in expected_catalog] == [3, 2, 1]
    assert [item["id"] for item in collect(history_url, admin)] == [item["id"] for item in expected_history]
    assert [item["id"] for item in collect(catalog_url, staff)] == [item["id"] for item in expected_catalog]
