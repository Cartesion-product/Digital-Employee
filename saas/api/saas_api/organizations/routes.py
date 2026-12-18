"""Enterprise APIs for the desktop and same-origin Web clients."""

from secrets import compare_digest
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials

from ..auth.browser import BROWSER_COOKIE, SESSION_COOKIE
from ..auth.limits import allow_attempt
from ..auth.routes import access_token, bearer
from ..auth.schemas import Account
from ..auth.service import AuthService
from ..errors import ApiError
from ..quotas import QuotaDirectory, QuotaPolicyChange, QuotaUsage, member_quota_usage, quota_directory, set_quota_policy
from .release_routes import release_routes
from .usage import UsageFilters, UsageReport, usage_report
from .resource_routes import resource_routes
from .context import AccountContext, read_context
from .departments import (
    DepartmentChange,
    DepartmentDirectory,
    DepartmentRow,
    NewDepartment,
    change_department,
    create_department,
    department_directory,
)
from .invitations import InvitationCode, Invitations, InvitationView, InviteEmployee, ManagedInvitations
from .management import (
    AuditView,
    MemberChange,
    MemberView,
    TenantStatus,
    change_member,
    change_tenant_status,
    leave,
    tenant_audit,
)
from .platform import OpenTenant, PlatformTenants, TenantDetail, TenantPage
from .members import MemberDirectory, list_members, transfer_admin
from .platform_accounts import AuditPage, UserPage, UserStatus, UserView, change_user_status, list_users, platform_audit


def organization_routes(auth: AuthService, invitations: Invitations, tenants: PlatformTenants) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["organizations"])

    def account_for(
        request: Request,
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        if "authorization" in request.headers:
            return auth.account(access_token(authorization))
        if request.method != "GET":
            cookie = request.cookies.get(BROWSER_COOKIE, "")
            csrf = request.headers.get("X-Hermes-CSRF", "")
            if not cookie or not compare_digest(cookie.encode(), csrf.encode()):
                raise ApiError(403, "invalid_browser_request", "Refresh this page and try again")
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    Identity = Annotated[Account, Depends(account_for)]

    @router.get("/context")
    def context(account: Identity) -> AccountContext:
        with auth.sessions() as db:
            return read_context(db, account)

    @router.get("/invitations")
    def list_invitations(account: Identity) -> list[InvitationView]:
        return invitations.list_for(account)

    @router.post("/invitations/preview")
    def preview_invitation(body: InvitationCode, account: Identity) -> InvitationView:
        allow_attempt(auth.sessions, (f"invitation:redeem:{account.id}", 20))
        return invitations.preview(account, body.code)

    @router.post("/invitations/{invitation_id}/accept")
    def accept_invitation(
        invitation_id: UUID, body: InvitationCode, account: Identity, request: Request
    ) -> InvitationView:
        allow_attempt(auth.sessions, (f"invitation:redeem:{account.id}", 20))
        return invitations.accept(account, invitation_id, body.code, request.state.request_id)

    @router.post("/tenants/{tenant_id}/invitations", status_code=201)
    def issue_invitation(
        tenant_id: UUID,
        body: InviteEmployee,
        account: Identity,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100, pattern=r"^[!-~]+$")],
    ) -> InvitationView:
        allow_attempt(auth.sessions, (f"invitation:issue:{account.id}", 20))
        return invitations.issue(account, tenant_id, body, key, request.state.request_id)

    @router.get("/tenants/{tenant_id}/invitations")
    def managed_invitations(
        tenant_id: UUID,
        account: Identity,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> ManagedInvitations:
        return invitations.for_manager(account, tenant_id, cursor, limit)

    @router.post("/tenants/{tenant_id}/invitations/{invitation_id}/resend")
    def resend_employee(
        tenant_id: UUID,
        invitation_id: UUID,
        account: Identity,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100, pattern=r"^[!-~]+$")],
    ) -> InvitationView:
        allow_attempt(auth.sessions, (f"invitation:issue:{account.id}", 20))
        return invitations.resend_employee(account, tenant_id, invitation_id, key, request.state.request_id)

    @router.post("/tenants/{tenant_id}/invitations/{invitation_id}/revoke")
    def revoke_invitation(tenant_id: UUID, invitation_id: UUID, account: Identity, request: Request) -> InvitationView:
        return invitations.revoke(account, tenant_id, invitation_id, request.state.request_id)

    @router.patch("/tenants/{tenant_id}/members/{membership_id}")
    def update_member(
        tenant_id: UUID,
        membership_id: UUID,
        body: MemberChange,
        account: Identity,
        request: Request,
    ) -> MemberView:
        with auth.sessions.begin() as db:
            return change_member(db, tenant_id, account.id, membership_id, body, request.state.request_id)

    @router.get("/tenants/{tenant_id}/members")
    def members(
        tenant_id: UUID,
        account: Identity,
        q: Annotated[str, Query(max_length=320)] = "",
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        department_id: UUID | None = None,
    ) -> MemberDirectory:
        with auth.sessions() as db:
            return list_members(db, tenant_id, account.id, q, cursor, limit, department_id)

    @router.post("/tenants/{tenant_id}/members/{membership_id}/transfer-admin")
    def handoff(tenant_id: UUID, membership_id: UUID, account: Identity, request: Request) -> MemberView:
        with auth.sessions.begin() as db:
            return transfer_admin(db, tenant_id, account.id, membership_id, request.state.request_id)

    @router.post("/tenants/{tenant_id}/memberships/me/leave")
    def leave_tenant(tenant_id: UUID, account: Identity, request: Request) -> MemberView:
        with auth.sessions.begin() as db:
            return leave(db, tenant_id, account.id, request.state.request_id)

    @router.patch("/ops/tenants/{tenant_id}", response_model_exclude_none=True)
    def update_tenant(tenant_id: UUID, body: TenantStatus, account: Identity, request: Request) -> TenantStatus:
        with auth.sessions.begin() as db:
            return change_tenant_status(db, tenant_id, account.id, body, request.state.request_id)

    @router.get("/ops/tenants")
    def list_tenants(
        account: Identity,
        q: Annotated[str, Query(max_length=160)] = "",
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> TenantPage:
        return tenants.list(account.id, q, cursor, limit)

    @router.get("/ops/tenants/{tenant_id}")
    def get_tenant_detail(tenant_id: UUID, account: Identity) -> TenantDetail:
        return tenants.detail(account.id, tenant_id)

    @router.post("/ops/tenants", status_code=201)
    def open_tenant(
        account: Identity,
        body: OpenTenant,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100, pattern=r"^[!-~]+$")],
    ) -> TenantDetail:
        return tenants.open(account, body, key, request.state.request_id)

    @router.post("/ops/tenants/{tenant_id}/admin-invitations")
    def resend_admin(
        tenant_id: UUID,
        account: Identity,
        request: Request,
        key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=100, pattern=r"^[!-~]+$")],
    ) -> InvitationView:
        return tenants.resend_admin(account, tenant_id, key, request.state.request_id)

    @router.get("/ops/users")
    def users(
        account: Identity,
        q: Annotated[str, Query(max_length=320)] = "",
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> UserPage:
        with auth.sessions() as db:
            return list_users(db, account.id, q, cursor, limit)

    @router.patch("/ops/users/{user_id}")
    def update_user(user_id: UUID, body: UserStatus, account: Identity, request: Request) -> UserView:
        with auth.sessions.begin() as db:
            return change_user_status(db, account.id, user_id, body, request.state.request_id)

    @router.get("/ops/audit")
    def ops_audit(
        account: Identity,
        tenant_id: UUID | None = None,
        object_id: UUID | None = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> AuditPage:
        with auth.sessions() as db:
            return platform_audit(db, account.id, tenant_id, object_id, cursor, limit)

    @router.get("/tenants/{tenant_id}/audit")
    def list_audit(
        tenant_id: UUID, account: Identity, limit: Annotated[int, Query(ge=1, le=100)] = 50
    ) -> list[AuditView]:
        with auth.sessions() as db:
            return tenant_audit(db, tenant_id, account.id, limit)

    @router.get("/tenants/{tenant_id}/departments")
    def departments(tenant_id: UUID, account: Identity) -> DepartmentDirectory:
        with auth.sessions() as db:
            return department_directory(db, tenant_id, account.id)

    @router.post("/tenants/{tenant_id}/departments", status_code=201)
    def add_department(tenant_id: UUID, body: NewDepartment, account: Identity, request: Request) -> DepartmentRow:
        with auth.sessions.begin() as db:
            return create_department(db, tenant_id, account.id, body, request.state.request_id)

    @router.patch("/tenants/{tenant_id}/departments/{department_id}")
    def edit_department(
        tenant_id: UUID,
        department_id: UUID,
        body: DepartmentChange,
        account: Identity,
        request: Request,
    ) -> DepartmentRow:
        with auth.sessions.begin() as db:
            return change_department(db, tenant_id, account.id, department_id, body, request.state.request_id)

    @router.get("/tenants/{tenant_id}/limits", response_model=QuotaDirectory)
    def tenant_limits(tenant_id: UUID, account: Identity) -> QuotaDirectory:
        with auth.sessions() as db:
            return quota_directory(db, tenant_id, account.id)

    @router.put("/tenants/{tenant_id}/limits", response_model=QuotaDirectory)
    def update_tenant_limit(
        tenant_id: UUID,
        body: QuotaPolicyChange,
        account: Identity,
        request: Request,
    ) -> QuotaDirectory:
        with auth.sessions.begin() as db:
            set_quota_policy(db, tenant_id, account.id, body, request.state.request_id)
            return quota_directory(db, tenant_id, account.id)

    @router.get("/tenants/{tenant_id}/usage", response_model=QuotaUsage)
    def tenant_usage(tenant_id: UUID, account: Identity) -> QuotaUsage:
        with auth.sessions() as db:
            return member_quota_usage(db, tenant_id, account.id)

    @router.get("/tenants/{tenant_id}/usage/calls", response_model=UsageReport)
    def tenant_calls(tenant_id: UUID, account: Identity, filters: Annotated[UsageFilters, Query()]):
        with auth.sessions() as db:
            return usage_report(db, tenant_id, account.id, filters)

    router.include_router(release_routes(auth, account_for))
    router.include_router(resource_routes(auth, account_for))
    return router
