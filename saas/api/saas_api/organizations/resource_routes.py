"""Management API shared with the enterprise console."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..auth.schemas import Account
from ..errors import ApiError
from .definitions import Kind
from .resources import Library, metadata, test_connection

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100, pattern=r"^[!-~]+$")]


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


class Edit(Condition):
    definition: dict


def resource_routes(auth, account_for):
    router = APIRouter(prefix="/tenants/{tenant_id}")
    Identity = Annotated[Account, Depends(account_for)]

    @router.get("/{kind}")
    def listing(tenant_id: UUID, kind: Kind, account: Identity, q: str = "", cursor: UUID | None = None,
                limit: Annotated[int, Query(ge=1, le=100)] = 30):
        with auth.sessions() as db:
            return Library(db, tenant_id, account.id).listing(kind, q, cursor, limit)

    @router.get("/{kind}/{resource_id}")
    def detail(tenant_id: UUID, kind: Kind, resource_id: UUID, account: Identity, version_id: UUID | None = None):
        with auth.sessions() as db:
            library = Library(db, tenant_id, account.id)
            row = library.resource(kind, resource_id)
            history = library.history(row)
            selected = next((v for v in history if v.id == version_id), None) if version_id else history[0]
            if not selected:
                raise ApiError(404, "version_not_found", "找不到此版本。")
            return {**metadata(selected), "definition": selected.definition, "active": row.active,
                    "versions": [metadata(v) for v in history]}

    @router.post("/{kind}", status_code=201)
    def create(tenant_id: UUID, kind: Kind, account: Identity, request: Request, key: Key, body: dict):
        with auth.sessions.begin() as db:
            return Library(db, tenant_id, account.id, request.state.request_id).save(kind, body, key)

    @router.patch("/{kind}/{resource_id}")
    def edit(tenant_id: UUID, kind: Kind, resource_id: UUID, account: Identity, request: Request, key: Key, body: Edit):
        with auth.sessions.begin() as db:
            return Library(db, tenant_id, account.id, request.state.request_id).save(
                kind, body.definition, key, resource_id, body.revision
            )

    @router.post("/{kind}/{resource_id}/disable")
    def disable(tenant_id: UUID, kind: Kind, resource_id: UUID, account: Identity, request: Request, body: Condition):
        with auth.sessions.begin() as db:
            return Library(db, tenant_id, account.id, request.state.request_id).disable(kind, resource_id, body.revision)

    @router.post("/connectors/{resource_id}/test")
    def check(tenant_id: UUID, resource_id: UUID, account: Identity, request: Request, body: Condition):
        return test_connection(auth, tenant_id, account.id, resource_id, body.revision, request.state.request_id)

    @router.post("/agents/{resource_id}/preview")
    def preview(tenant_id: UUID, resource_id: UUID, account: Identity, body: Condition):
        with auth.sessions() as db:
            return Library(db, tenant_id, account.id).preview(resource_id, body.revision)

    return router
