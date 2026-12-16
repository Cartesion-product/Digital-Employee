"""Tenant-locked publishing and live department checks for every read."""

from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import StringConstraints, Field
from sqlalchemy import and_, false, or_, select

from ..errors import ApiError
from ..models import PasswordIdentity
from . import packages
from .management import audit, require_member
from .models import Department, MemberDepartment, Tenant
from .resource_models import Release, ReleaseDepartment, Resource, Version
from .definitions import Condition
from .resources import Library


class Publish(Condition):
    version: int = Field(ge=1, le=2147483647)
    changes: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


def unavailable():
    return ApiError(404, "release_not_found", "此版本已撤回、已停用或不在你的部门范围内。")


def summary(row):
    return {
        "id": row.id, "template_id": row.template_id, "revision": row.revision, "version": row.version,
        "created_at": row.created_at,
        **{k: row.manifest[k] for k in ("name", "changes", "sha256", "bytes", "model_preference")},
    }


def admin_summary(row, email):
    return {
        **summary(row), "actor_id": row.actor_id, "publisher": email,
        "department_ids": row.manifest["department_ids"], "withdrawn_at": row.withdrawn_at,
    }


def cursor_filter(query, db, tenant_id, cursor):
    if not cursor:
        return query
    created_at = db.scalar(select(Release.created_at).where(Release.tenant_id == tenant_id, Release.id == cursor))
    if created_at is None:
        return query.where(false())
    return query.where(or_(Release.created_at < created_at,
                           and_(Release.created_at == created_at, Release.id < cursor)))


def latest(library, template_id, before=None):
    query = select(Release).where(Release.tenant_id == library.tenant.id, Release.template_id == template_id)
    if before is not None:
        query = query.where(Release.version < before)
    return library.db.scalar(query.order_by(Release.version.desc()).limit(1))


def publish(library: Library, template_id, body: Publish, key):
    db, tenant_id = library.db, library.tenant.id
    fingerprint = sha256(f"{tenant_id}/{library.actor}/{template_id}/publish/{key}".encode()).hexdigest()
    previous = db.scalar(select(Release).where(Release.request_hash == fingerprint))
    if previous:
        if (previous.revision, previous.version, previous.manifest["changes"]) != (body.revision, body.version, body.changes):
            raise ApiError(409, "idempotency_conflict", "此提交标识已用于其他发布内容。")
        return summary(previous)
    last = latest(library, template_id)
    if body.version != (last.version + 1 if last else 1):
        raise ApiError(409, "release_changed", "发布版本已更新，请重新预览草稿并检查权限变化。")
    skill_files = {}
    preview = library.preview(template_id, body.revision, skill_files=skill_files)
    release_id = uuid4()
    manifest, payload = packages.build(skill_files, preview, tenant_id, release_id, body.version, body.changes)
    row = Release(id=release_id, tenant_id=tenant_id, template_id=template_id, version=body.version,
                  revision=body.revision, actor_id=library.actor, request_hash=fingerprint,
                  manifest=manifest, archive=payload)
    db.add(row)
    db.flush()
    db.add_all(ReleaseDepartment(tenant_id=tenant_id, release_id=row.id, department_id=UUID(item))
               for item in manifest["department_ids"])
    library.record("release.published", row.id)
    db.flush()
    return summary(row)


def managed(library, release_id):
    row = library.db.scalar(select(Release).where(Release.id == release_id, Release.tenant_id == library.tenant.id))
    if not row:
        raise unavailable()
    return row


def withdraw(library, release_id):
    row = managed(library, release_id)
    if not row.withdrawn_at:
        row.withdrawn_at = datetime.now(UTC)
        library.record("release.withdrawn", row.id)
    return {"id": row.id, "withdrawn_at": row.withdrawn_at}


def history(library, template_id=None, department_id=None, cursor=None, limit=30):
    query = select(Release, PasswordIdentity.email).outerjoin(PasswordIdentity, PasswordIdentity.user_id == Release.actor_id).where(
        Release.tenant_id == library.tenant.id
    )
    if template_id:
        query = query.where(Release.template_id == template_id)
    if department_id:
        query = query.join(ReleaseDepartment, ReleaseDepartment.release_id == Release.id).where(
            ReleaseDepartment.department_id == department_id
        )
    query = cursor_filter(query, library.db, library.tenant.id, cursor)
    rows = library.db.execute(query.order_by(Release.created_at.desc(), Release.id.desc()).limit(limit + 1)).all()
    current = live_resources(library.db, library.tenant.id, [r for r, _ in rows])
    return {"items": [{**admin_summary(r, email), "available": not r.withdrawn_at and active(r.manifest, current)}
                      for r, email in rows[:limit]],
            "next_cursor": rows[limit - 1][0].id if len(rows) > limit else None}


def live_resources(db, tenant_id, rows):
    """Batch status and current tool policy checks without loading draft contents or ZIPs."""
    ids = {r.template_id for r in rows}
    for row in rows:
        for ref in row.manifest["skills"] + row.manifest["connectors"]:
            ids.add(UUID(ref["id"]))
    current = db.execute(
        select(Resource.id, Version.definition).outerjoin(Version, and_(
            Resource.kind == "connectors", Resource.id == Version.resource_id, Resource.revision == Version.revision
        )).where(Resource.tenant_id == tenant_id, Resource.active, Resource.id.in_(ids))
    )
    return {str(resource_id): definition for resource_id, definition in current}


def active(manifest, current):
    if manifest["template_id"] not in current or any(s["id"] not in current for s in manifest["skills"]):
        return False
    for ref in manifest["connectors"]:
        definition = current.get(ref["id"])
        if (not definition or definition["url"] != ref["url"] or definition["authorization"] != ref["authorization"]
                or not set(ref["tools"]).issubset(definition["tools"])):
            return False
    return True


class Catalog:
    def __init__(self, db, tenant_id, actor, department_id=None):
        self.db = db
        # Serialize the check with transfers, withdrawal, suspension and resource edits.
        self.tenant = db.get(Tenant, tenant_id, with_for_update={"read": True})
        if not self.tenant:
            raise ApiError(404, "tenant_not_found", "企业不存在。")
        self.member = require_member(db, self.tenant, actor, "catalog.read")
        self.scope = set(db.scalars(select(Department.id).join(
            MemberDepartment, Department.id == MemberDepartment.department_id
        ).where(Department.tenant_id == tenant_id, Department.active,
                MemberDepartment.membership_id == self.member.id)))
        if department_id is not None:
            self.scope.intersection_update({department_id})
        grants = select(ReleaseDepartment.release_id).where(
            ReleaseDepartment.tenant_id == tenant_id, ReleaseDepartment.department_id.in_(self.scope)
        )
        self.query = select(Release).where(
            Release.tenant_id == tenant_id, Release.withdrawn_at.is_(None), Release.id.in_(grants)
        )

    def checked(self, rows, download=False):
        if not rows:
            return []
        keys = packages.trusted_keys()
        for row in rows:
            m = row.manifest
            packages.verify(m, row.archive if download else None, keys)
            if ((m["tenant_id"], m["release_id"], m["template_id"], m["version"], m["revision"])
                    != (str(self.tenant.id), str(row.id), str(row.template_id), row.version, row.revision)
                    or not self.scope.intersection(map(UUID, m["department_ids"]))):
                raise unavailable()
        current = live_resources(self.db, self.tenant.id, rows)
        return [row for row in rows if active(row.manifest, current)]

    def listing(self, template_id=None, cursor=None, limit=30, *, include_manifest=False):
        query = self.query
        if template_id:
            query = query.where(Release.template_id == template_id)
        items = []
        while len(items) <= limit:
            page = cursor_filter(query, self.db, self.tenant.id, cursor)
            rows = self.db.scalars(page.order_by(Release.created_at.desc(), Release.id.desc())
                                   .limit(limit + 1)).all()
            for row in self.checked(rows):
                item = summary(row)
                if include_manifest:
                    item["manifest"] = row.manifest
                items.append(item)
            if len(rows) <= limit:
                break
            cursor = rows[-1].id
        return {"items": items[:limit], "next_cursor": items[limit - 1]["id"] if len(items) > limit else None}

    def read(self, release_id, *, download_request=None):
        rows = self.db.scalars(self.query.where(Release.id == release_id)).all()
        visible = self.checked(rows, download=bool(download_request))
        if not visible:
            raise unavailable()
        if download_request:
            audit(self.db, self.tenant.id, self.member.user_id, self.member.role,
                  "release.downloaded", release_id, download_request)
        return visible[0]
