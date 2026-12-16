"""Bearer and same-origin Web access to releases. Register before generic resource routes."""

from base64 import b64encode
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from ..auth.schemas import Account
from .packages import trusted_keys
from .releases import Catalog, Publish, history, publish, withdraw
from .resource_routes import Key
from .resources import Library

Limit = Annotated[int, Query(ge=1, le=100)]


def archive_response(row):
    return Response(row.archive, media_type="application/zip", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'attachment; filename="zeroth-{row.template_id}-v{row.version}.zip"',
        "X-Content-SHA256": row.manifest["sha256"],
    })


def release_routes(auth, account_for):
    router = APIRouter(prefix="/tenants/{tenant_id}")
    Identity = Annotated[Account, Depends(account_for)]

    @router.post("/agents/{template_id}/releases", status_code=201)
    def create(tenant_id: UUID, template_id: UUID, request: Request, account: Identity, key: Key, body: Publish):
        with auth.sessions.begin() as db:
            library = Library(db, tenant_id, account.id, request.state.request_id)
            return publish(library, template_id, body, key)

    @router.get("/releases")
    def releases(tenant_id: UUID, account: Identity, template_id: UUID | None = None,
                 department_id: UUID | None = None, cursor: UUID | None = None, limit: Limit = 30):
        with auth.sessions() as db:
            return history(Library(db, tenant_id, account.id), template_id, department_id, cursor, limit)

    @router.post("/releases/{release_id}/withdraw")
    def revoke(tenant_id: UUID, release_id: UUID, account: Identity, request: Request):
        with auth.sessions.begin() as db:
            return withdraw(Library(db, tenant_id, account.id, request.state.request_id), release_id)

    @router.get("/catalog")
    def catalog(tenant_id: UUID, account: Identity, template_id: UUID | None = None,
                cursor: UUID | None = None, limit: Limit = 30, department_id: UUID | None = None,
                include_manifest: bool = False):
        with auth.sessions() as db:
            return Catalog(db, tenant_id, account.id, department_id).listing(
                template_id, cursor, limit, include_manifest=include_manifest
            )

    @router.get("/release-keys")
    def keys(tenant_id: UUID, account: Identity):
        with auth.sessions() as db:
            Catalog(db, tenant_id, account.id)
            return {kid: b64encode(key.public_bytes_raw()).decode() for kid, key in trusted_keys().items()}

    @router.get("/releases/{release_id}/manifest")
    def manifest(tenant_id: UUID, release_id: UUID, account: Identity, department_id: UUID | None = None):
        with auth.sessions() as db:
            return Catalog(db, tenant_id, account.id, department_id).read(release_id).manifest

    @router.get("/releases/{release_id}/download", response_class=Response)
    def download(tenant_id: UUID, release_id: UUID, account: Identity, request: Request,
                 department_id: UUID | None = None):
        with auth.sessions.begin() as db:
            row = Catalog(db, tenant_id, account.id, department_id).read(
                release_id, download_request=request.state.request_id
            )
            return archive_response(row)

    return router
