"""Immutable task ownership and live access checks for desktop sessions."""

from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .auth.routes import access_token, bearer
from .auth.schemas import Account
from .auth.service import AuthService
from .errors import ApiError
from .organizations.context import read_context
from .organizations.models import Tenant
from .task_models import TaskOwner


class PersonalSpace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["personal"]


class EnterpriseSpace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["enterprise"]
    tenant_id: UUID
    membership_id: UUID
    department_id: UUID


Space = Annotated[PersonalSpace | EnterpriseSpace, Field(discriminator="kind")]


class StartTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    space: Space


class TaskOwnership(BaseModel):
    task_id: UUID
    user_id: UUID
    space: Space
    payer_id: UUID


def task_space(task: TaskOwner) -> Space:
    if task.tenant_id is None:
        return PersonalSpace(kind="personal")
    return EnterpriseSpace(
        kind="enterprise", tenant_id=task.tenant_id,
        membership_id=task.membership_id, department_id=task.department_id,
    )


def check_space(db: Session, account: Account, space: Space) -> None:
    if isinstance(space, PersonalSpace):
        return
    context = read_context(db, account)
    membership = next(
        (item for item in context.memberships
         if item.tenant_id == space.tenant_id and item.membership_id == space.membership_id),
        None,
    )
    if not membership or "model.invoke" not in membership.permissions:
        raise ApiError(403, "task_membership_unavailable", "Enterprise access is unavailable")
    if not any(department.id == space.department_id for department in membership.departments):
        raise ApiError(403, "task_department_unavailable", "The task department is no longer available")


def task_view(task: TaskOwner) -> TaskOwnership:
    return TaskOwnership(
        task_id=task.id,
        user_id=task.user_id,
        space=task_space(task),
        payer_id=task.tenant_id or task.personal_workspace_id,
    )


def start_task(db: Session, account: Account, body: StartTask) -> TaskOwnership:
    lookup = select(TaskOwner).where(TaskOwner.user_id == account.id, TaskOwner.request_id == body.request_id)
    task = db.scalar(lookup)
    if task is None:
        if isinstance(body.space, EnterpriseSpace):
            # Organization writes take the exclusive lock on this same tenant row.
            db.get(Tenant, body.space.tenant_id, with_for_update={"read": True})
        check_space(db, account, body.space)
        enterprise = body.space.model_dump(exclude={"kind"})
        if isinstance(body.space, EnterpriseSpace):
            enterprise["personal_workspace_id"] = None
        else:
            enterprise["personal_workspace_id"] = account.personal_workspace_id
        db.execute(
            insert(TaskOwner)
            .values(id=uuid4(), user_id=account.id, request_id=body.request_id, **enterprise)
            .on_conflict_do_nothing(index_elements=[TaskOwner.user_id, TaskOwner.request_id])
        )
        task = db.scalars(lookup).one()
    if task_space(task) != body.space:
        raise ApiError(409, "task_ownership_conflict", "This request already belongs to a different workspace")
    check_space(db, account, task_space(task))
    return task_view(task)


def require_task_access(db: Session, account: Account, task_id: UUID) -> TaskOwnership:
    task = db.scalar(select(TaskOwner).where(TaskOwner.id == task_id, TaskOwner.user_id == account.id))
    if task is None:
        raise ApiError(404, "task_not_found", "Task not found")
    check_space(db, account, task_space(task))
    return task_view(task)


def task_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

    def account_for(
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(access_token(authorization))

    Identity = Annotated[Account, Depends(account_for)]

    @router.post("")
    def create(body: StartTask, account: Identity) -> TaskOwnership:
        with auth.sessions.begin() as db:
            return start_task(db, account, body)

    @router.get("/{task_id}")
    def read(task_id: UUID, account: Identity) -> TaskOwnership:
        with auth.sessions() as db:
            return require_task_access(db, account, task_id)

    return router
