"""Tenant-scoped resource writes, immutable references and preview."""

import os
from datetime import UTC, datetime
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from ..catalog import choices, require_model
from ..models import User
from ..errors import ApiError
from .definitions import Agent, Connector, Kind, Skill, manifest, parse
from .management import audit, checked_departments, get_tenant, require_member
from .models import MemberDepartment, Membership
from .resource_models import Resource, Version


def metadata(version):
    return dict(id=version.resource_id, version_id=version.id, revision=version.revision,
                version=version.version, created_at=version.created_at)


def stale():
    return ApiError(409, "resource_changed", "已保存更新版本，请重新打开后编辑。")


class Library:
    def __init__(self, db: Session, tenant_id: UUID, actor: UUID, request_id: str = ""):
        self.db = db
        self.tenant = get_tenant(db, tenant_id, lock=bool(request_id))
        self.actor = actor
        self.role = require_member(db, self.tenant, actor, "tenant.resources.manage").role
        self.request_id = request_id

    def record(self, action, target):
        audit(self.db, self.tenant.id, self.actor, self.role, action, target, self.request_id)

    def resource(self, kind: Kind, resource_id: UUID):
        row = self.db.get(Resource, resource_id)
        if not row or row.tenant_id != self.tenant.id or row.kind != kind:
            raise ApiError(404, "resource_not_found", "找不到此资源。")
        return row

    def listing(self, kind, q="", cursor=None, limit=30):
        query = select(Resource).where(Resource.tenant_id == self.tenant.id, Resource.kind == kind)
        if q:
            query = query.where(Resource.name.icontains(q[:100], autoescape=True))
        if cursor:
            query = query.where(Resource.id > cursor)
        rows = self.db.scalars(query.order_by(Resource.id).limit(limit + 1)).all()
        return {"items": [dict(id=r.id, name=r.name, active=r.active, revision=r.revision,
                               reachable=r.reachable, checked_at=r.checked_at) for r in rows[:limit]],
                "next_cursor": rows[limit - 1].id if len(rows) > limit else None}

    def current(self, row):
        return self.db.scalars(select(Version).where(
            Version.resource_id == row.id, Version.revision == row.revision
        )).one()

    def history(self, row):
        return self.db.scalars(select(Version).where(Version.resource_id == row.id)
                               .options(defer(Version.definition)).order_by(Version.revision.desc())).all()

    def available(self, kind):
        query = select(Resource, Version).join(Version, Resource.id == Version.resource_id).where(
            Resource.tenant_id == self.tenant.id, Resource.kind == kind, Resource.active
        ).order_by(Resource.name, Version.revision.desc())
        if kind == "skills":
            query = query.options(defer(Version.definition))
        return self.db.execute(query).all()

    def references(self, kind, ids):
        if not ids:
            return {}
        rows = self.db.execute(select(Resource, Version).join(Version, Resource.id == Version.resource_id).where(
            Resource.tenant_id == self.tenant.id, Resource.kind == kind, Version.id.in_(ids)
        ))
        found = {v.id: (r, v) for r, v in rows}
        if set(found) != set(ids):
            raise ApiError(422, "missing_dependency", "依赖版本不存在或不属于本企业。")
        for r, _ in found.values():
            if not r.active:
                raise ApiError(422, "dependency_disabled", f"资源已停用：{r.name}")
        if len({row.id for row, _ in found.values()}) != len(found):
            raise ApiError(422, "version_conflict", "同一资源只能使用一个版本。")
        return found

    def validate(self, body, resource_id=None, *, skill_files=None):
        if isinstance(body, Connector):
            return {}
        skill_ids = body.skills if isinstance(body, Agent) else body.dependencies
        skills = []
        for row, version in self.references("skills", skill_ids).values():
            if row.id == resource_id:
                raise ApiError(422, "self_dependency", "技能不能依赖自身。")
            skill = parse("skills", version.definition)
            if not set(skill.dependencies).issubset(skill_ids):
                raise ApiError(422, "missing_dependency", f"请同时勾选 {skill.name} 的依赖版本。")
            if skill_files is not None:
                skill_files[version.id] = skill
            skills.append({**metadata(version), "name": skill.name, "files": manifest(skill), "entry": skill.entry})
        if isinstance(body, Skill):
            return {}
        checked_departments(self.db, self.tenant.id, set(body.departments))
        if body.model_preference:
            require_model(choices(self.db, self.tenant), body.model_preference)
        connectors = []
        ids = {ref.version_id for ref in body.tools}
        for row, version in self.references("connectors", ids).values():
            connector = parse("connectors", version.definition)
            current = self.current(row).definition
            tools = sorted({ref.tool for ref in body.tools if ref.version_id == version.id})
            if not set(tools) <= set(connector.tools) & set(current["tools"]):
                raise ApiError(422, "tool_denied", f"{connector.name} 未允许所选工具，请核对工具清单。")
            if current["url"] != connector.url or current["authorization"] != connector.authorization:
                raise ApiError(422, "connector_changed", f"{connector.name} 已更换地址或授权方式，请重新选择版本。")
            connectors.append({**metadata(version), "name": connector.name, "tools": tools,
                               "authorization": connector.authorization, "url": connector.url})
        return {"template": body.model_dump(mode="json"), "skills": skills, "connectors": connectors}

    def save(self, kind, values, key, resource_id=None, revision=0):
        body = parse(kind, values)
        content = body.model_dump(mode="json")
        fingerprint = sha256(f"{self.tenant.id}/{self.actor}/{kind}/{resource_id}/{key}".encode()).hexdigest()
        previous = self.db.scalar(select(Version).where(Version.request_hash == fingerprint))
        if previous:
            if previous.definition != content or previous.revision != revision + 1:
                raise ApiError(409, "idempotency_conflict", "此提交标识已用于其他内容，请刷新页面。")
            return metadata(previous)
        if self.db.scalar(select(Resource.id).where(
            Resource.tenant_id == self.tenant.id, Resource.kind == kind, Resource.name == body.name,
            Resource.id != resource_id,
        )):
            raise ApiError(409, "resource_duplicate", "名称已存在，请打开原记录添加版本。")
        if resource_id:
            row = self.resource(kind, resource_id)
            if not row.active or row.revision != revision:
                raise stale()
        else:
            if revision:
                raise stale()
            row = Resource(id=uuid4(), tenant_id=self.tenant.id, kind=kind)
        self.validate(body, row.id)
        label = body.version if isinstance(body, Skill) else str(revision + 1)
        if self.db.scalar(select(Version.id).where(Version.resource_id == row.id, Version.version == label)):
            raise ApiError(409, "duplicate_version", "该版本号已使用，请填写新版本号。")
        row.name = body.name
        row.revision = revision + 1
        row.reachable = row.checked_at = None
        self.db.add(row)
        self.db.flush()
        version = Version(id=uuid4(), resource_id=row.id, revision=row.revision, version=label,
                          tenant_id=self.tenant.id, definition=content, request_hash=fingerprint, actor_id=self.actor)
        self.db.add(version)
        self.record(f"{kind}.saved", version.id)
        self.db.flush()
        return metadata(version)

    def disable(self, kind, resource_id, revision):
        row = self.resource(kind, resource_id)
        if row.revision != revision:
            raise stale()
        if row.active:
            row.active = False
            self.record(f"{kind}.disabled", row.id)
        return {"active": False}

    def model_access(self, agent: Agent):
        """Count each active member once, even when multiple departments are selected."""
        eligible = select(MemberDepartment.membership_id).where(
            MemberDepartment.tenant_id == self.tenant.id, MemberDepartment.department_id.in_(agent.departments)
        )
        policies = self.db.scalars(
            select(Membership.model_codes).join(User, User.id == Membership.user_id).where(
                Membership.tenant_id == self.tenant.id, Membership.id.in_(eligible),
                Membership.status == "active", User.disabled_at.is_(None),
            )
        )
        available = {m.code for m in choices(self.db, self.tenant)}
        counts = {"allowed": 0, "alternative": 0, "blocked": 0}
        for policy in policies:
            codes = available if policy is None else available.intersection(policy)
            if not codes:
                counts["blocked"] += 1
            elif agent.model_preference and agent.model_preference not in codes:
                counts["alternative"] += 1
            else:
                counts["allowed"] += 1
        return counts

    def preview(self, resource_id, revision, *, skill_files=None):
        row = self.resource("agents", resource_id)
        if not row.active or revision != row.revision:
            raise stale()
        version = self.current(row)
        agent = parse("agents", version.definition)
        return {**metadata(version), **self.validate(agent, skill_files=skill_files),
                "model_access": self.model_access(agent)}


def probe(url):
    allowed = os.getenv("SAAS_MCP_TEST_URLS", "").split()
    if url not in allowed:
        raise ApiError(422, "endpoint_not_approved", "此地址尚未加入服务端测试白名单，请联系平台管理员。")
    target = urlsplit(url)
    client = HTTPSConnection if target.scheme == "https" else HTTPConnection
    connection = client(target.hostname, target.port, timeout=4)
    try:
        connection.request("HEAD", target.path or "/")
        with connection.getresponse() as response:
            return 200 <= response.status < 300 or response.status in (401, 403, 405)
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def test_connection(auth, tenant_id, actor, resource_id, revision, request_id):
    with auth.sessions() as db:
        library = Library(db, tenant_id, actor)
        row = library.resource("connectors", resource_id)
        if not row.active or row.revision != revision:
            raise stale()
        url = library.current(row).definition["url"]
    reachable = probe(url)
    with auth.sessions.begin() as db:
        library = Library(db, tenant_id, actor, request_id)
        row = library.resource("connectors", resource_id)
        if not row.active or row.revision != revision:
            raise stale()
        row.reachable = reachable
        row.checked_at = datetime.now(UTC)
        library.record("connectors.reachable" if reachable else "connectors.unreachable", row.id)
    return {"reachable": reachable}
