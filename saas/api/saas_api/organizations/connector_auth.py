"""Employee grants and managed proxies bound to a verified department release."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..errors import ApiError
from ..vault import seal
from .management import audit, get_tenant, require_member
from .models import Membership
from .releases import Catalog
from .resource_models import ConnectorGrant, ConnectorProxyCredential, Resource, Version


class ConnectorScope(BaseModel):
    membership_id: UUID
    department_id: UUID
    release_id: UUID


class Credential(BaseModel):
    credential: SecretStr = Field(min_length=1, max_length=8192)

    def secret(self) -> bytes:
        value = self.credential.get_secret_value()
        if not re.fullmatch(r"[!-~]{1,8192}", value):
            raise ApiError(422, "invalid_credential", "请使用不含空白字符的有效访问令牌。")
        return value.encode("ascii")


class ConnectorAuthorization(Credential):
    version_id: UUID


class ProxyCredential(Credential):
    revision: int = Field(ge=1)


class ConnectorStatus(BaseModel):
    connector_id: UUID
    version_id: UUID
    revision: int
    name: str
    authorization: str
    tools: list[str]
    state: str
    authorized: bool
    authorization_url: str | None = None
    expires_at: datetime | None = None


def authorization_url(tenant_id, connector_id, scope: ConnectorScope) -> str:
    return f"/enterprise/{tenant_id}/connectors/{connector_id}/authorize?" + urlencode(scope.model_dump())


def _connector(db: Session, tenant_id: UUID, connector_id: UUID) -> tuple[Resource, Version]:
    pair = db.execute(select(Resource, Version).join(Version, Version.resource_id == Resource.id).where(
        Resource.id == connector_id, Resource.tenant_id == tenant_id, Resource.kind == "connectors",
        Version.revision == Resource.revision,
    )).one_or_none()
    if not pair:
        raise ApiError(404, "connector_not_found", "找不到此连接。")
    return pair[0], pair[1]


def _proxy(db, tenant_id, connector_id):
    return db.scalar(select(ConnectorProxyCredential).filter_by(tenant_id=tenant_id, connector_id=connector_id))


def grant_state(grant: ConnectorGrant | None, version_id: UUID) -> str:
    if not grant:
        return "required"
    if grant.state == "revoked":
        return "revoked"
    if grant.version_id != version_id or grant.state == "expired" or (
        grant.expires_at and grant.expires_at <= datetime.now(UTC)
    ):
        return "expired"
    return "authorized" if grant.state == "active" and grant.token_ciphertext else "required"


def proxy_ready(record, version_id) -> bool:
    return bool(record and record.active and record.version_id == version_id and record.secret_ciphertext)


def admin_overview(db: Session, tenant_id: UUID, actor_id: UUID, connector_id: UUID) -> dict:
    require_member(db, get_tenant(db, tenant_id, lock=False), actor_id, "tenant.resources.manage")
    row, version = _connector(db, tenant_id, connector_id)
    grants = db.scalars(select(ConnectorGrant).join(Membership, Membership.id == ConnectorGrant.membership_id)
                        .where(ConnectorGrant.tenant_id == tenant_id, ConnectorGrant.connector_id == connector_id,
                               Membership.status == "active"))
    counts = dict.fromkeys(("authorized", "required", "expired", "revoked"), 0)
    for grant in grants:
        counts[grant_state(grant, version.id)] += 1
    return {
        "authorization": version.definition["authorization"],
        "proxy_configured": row.active and proxy_ready(_proxy(db, tenant_id, connector_id), version.id),
        "grant_counts": counts,
    }


@dataclass
class Access:
    member: Membership
    row: Resource
    version: Version
    tools: list[str]
    record: ConnectorGrant | ConnectorProxyCredential | None

    def status(self, scope: ConnectorScope) -> ConnectorStatus:
        mode = self.version.definition["authorization"]
        url, expires = None, None
        if mode == "proxy":
            state = "authorized" if proxy_ready(self.record, self.version.id) else "unavailable"
        else:
            state = grant_state(self.record, self.version.id)
            url = authorization_url(self.row.tenant_id, self.row.id, scope)
            expires = self.record.expires_at if self.record else None
        return ConnectorStatus(
            connector_id=self.row.id, version_id=self.version.id, revision=self.row.revision,
            name=self.row.name, authorization=mode, tools=self.tools, state=state,
            authorized=state == "authorized", authorization_url=url, expires_at=expires,
        )


def resolve(db, tenant_id, actor_id, connector_id, scope: ConnectorScope, *, invoke=False) -> Access:
    catalog = Catalog(db, tenant_id, actor_id, scope.department_id)
    if catalog.member.id != scope.membership_id:
        raise ApiError(404, "membership_changed", "成员身份已变化，请重新打开企业目录。")
    if invoke:
        require_member(db, catalog.tenant, actor_id, "model.invoke")
    release = catalog.read(scope.release_id)
    ref = next((item for item in release.manifest["connectors"] if item["id"] == str(connector_id)), None)
    if not ref:
        raise ApiError(404, "connector_not_assigned", "此助手未获此连接的使用权限。")
    row, version = _connector(db, tenant_id, connector_id)
    if version.definition["authorization"] == "proxy":
        record = _proxy(db, tenant_id, connector_id)
    else:
        record = db.scalar(select(ConnectorGrant).filter_by(
            tenant_id=tenant_id, membership_id=catalog.member.id, connector_id=connector_id
        ))
    return Access(catalog.member, row, version, ref["tools"], record)


def authorize(db, tenant_id, actor_id, connector_id, scope, body: ConnectorAuthorization, request_id):
    get_tenant(db, tenant_id, lock=True)
    access = resolve(db, tenant_id, actor_id, connector_id, scope)
    if body.version_id != access.version.id or access.version.definition["authorization"] != "employee":
        raise ApiError(409, "connector_changed", "连接定义已变化，请刷新后重试。")
    grant = access.record
    if not grant:
        grant = ConnectorGrant(
            id=uuid4(), tenant_id=tenant_id, membership_id=access.member.id, user_id=actor_id,
            connector_id=connector_id,
        )
        db.add(grant)
        access.record = grant
    grant.version_id = body.version_id
    grant.state = "active"
    grant.revoked_at = grant.revoke_reason = None
    grant.requested_at = grant.authorized_at = datetime.now(UTC)
    grant.expires_at = grant.authorized_at + timedelta(days=30)
    grant.token_ciphertext = seal(f"connector-grant:{grant.id}", body.secret())
    audit(db, tenant_id, actor_id, access.member.role, "connector.authorized", connector_id, request_id)
    return access.status(scope)


def invalidate(record, reason):
    if isinstance(record, ConnectorGrant):
        record.state = "revoked"
        record.revoked_at = datetime.now(UTC)
        record.revoke_reason = reason
        record.token_ciphertext = None
    else:
        record.active = False
        record.secret_ciphertext = b""


def revoke(db, tenant_id, actor_id, connector_id, scope, request_id):
    get_tenant(db, tenant_id, lock=True)
    access = resolve(db, tenant_id, actor_id, connector_id, scope)
    if access.version.definition["authorization"] != "employee":
        raise ApiError(403, "proxy_managed", "企业代理由管理员管理。")
    if access.record and access.record.state != "revoked":
        invalidate(access.record, "employee_revoked")
        audit(db, tenant_id, actor_id, access.member.role, "connector.revoked", connector_id, request_id)
    return access.status(scope)


def set_proxy(db, tenant_id, actor_id, connector_id, body: ProxyCredential, request_id):
    tenant = get_tenant(db, tenant_id, lock=True)
    member = require_member(db, tenant, actor_id, "tenant.resources.manage")
    row, version = _connector(db, tenant_id, connector_id)
    if not row.active or row.revision != body.revision or version.definition["authorization"] != "proxy":
        raise ApiError(409, "connector_changed", "连接定义已变化，请刷新后重试。")
    record = _proxy(db, tenant_id, connector_id)
    if not record:
        record = ConnectorProxyCredential(id=uuid4(), tenant_id=tenant_id, connector_id=connector_id)
        db.add(record)
    record.version_id = version.id
    record.secret_ciphertext = seal(f"connector-proxy:{record.id}", body.secret())
    record.active = True
    record.updated_at = datetime.now(UTC)
    audit(db, tenant_id, actor_id, member.role, "connector.proxy_configured", connector_id, request_id)
    return {"connector_id": connector_id, "configured": True}
