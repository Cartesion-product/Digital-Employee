"""Enterprise member and invitation screens."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, parsed, posted
from ..auth.limits import allow_attempt
from ..auth.service import AuthService
from ..errors import ApiError
from .departments import DepartmentRow, department_directory
from .console import badge, empty, icon, shell
from .enterprise import enterprise_problem, invitations_path, members_path
from .invitations import Invitations, InviteEmployee, ManagedInvitation
from .management import MemberChange, change_member, leave
from .members import DirectoryMember, list_members, transfer_admin
from .portal import DELIVERY_LABELS, INVITATION_LABELS, more

ROLES = {"admin": "企业管理员", "employee": "员工"}
MEMBER_STATES = {"active": "在职", "left": "已退出", "removed": "已移除"}


def department_options(departments: list[DepartmentRow], selected: list[UUID] | None = None) -> str:
    choices = []
    for department in departments:
        if department.active:
            checked = " checked" if selected and department.id in selected else ""
            choices.append(
                f'<label class="option"><input type="checkbox" name="department_ids" value="{department.id}"{checked}>'
                f"{escape(department.name)}</label>"
            )
    return f"<fieldset><legend>部门</legend>{''.join(choices)}</fieldset>" if choices else ""


def role_field(role: str) -> str:
    options = "".join(
        f'<option value="{key}"{" selected" if key == role else ""}>{label}</option>' for key, label in ROLES.items()
    )
    return f'<label>角色<select name="role">{options}</select></label>'


def member_actions(
    tenant_id: UUID,
    member: DirectoryMember,
    viewer_id: UUID,
    departments: list[DepartmentRow],
    csrf: str,
) -> str:
    if member.status != "active":
        return "—"
    path = f"{members_path(tenant_id)}/{member.id}"
    role = role_field(member.role) if member.id != viewer_id else ""
    edit = form(path, csrf, role + department_options(departments, member.department_ids), "保存成员")
    if member.id == viewer_id:
        return f"<details><summary>编辑</summary>{edit}</details>" if departments else "—"
    remove = form(path, csrf, field("status", "", "hidden", "removed"), "移除成员")
    transfer = ""
    if not member.account_disabled:
        transfer = "<p>交接成功后，当前账号保留企业成员身份并失去管理权限。</p>" + form(
            path + "/transfer", csrf, "", "交接管理员"
        )
    return f"<details><summary>编辑</summary>{edit}{remove}{transfer}</details>"


def invitation_actions(tenant_id: UUID, invite: ManagedInvitation, csrf: str) -> str:
    if invite.status not in {"pending", "expired"}:
        return "—"
    path = f"{invitations_path(tenant_id)}/{invite.id}"
    retry = form(path + "/resend", csrf, field("key", "", "hidden", str(uuid4())), "重发")
    withdraw = form(path + "/revoke", csrf, "", "撤回")
    return f"<details><summary>管理邀请</summary>{retry}{withdraw}</details>"


def submitted_key(values: dict) -> str:
    try:
        return str(UUID(values.get("key", "")))
    except ValueError:
        raise ApiError(422, "invalid_request", "Invalid form request") from None


def member_routes(auth: AuthService, invitations: Invitations) -> APIRouter:
    router = APIRouter(prefix="/enterprise", include_in_schema=False)

    def account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("/{tenant_id}/members")
    def member_list(
        request: Request, tenant_id: UUID, q: str = "", cursor: UUID | None = None, department_id: UUID | None = None
    ):
        try:
            actor = account(request)
            with auth.sessions() as db:
                data = list_members(db, tenant_id, actor.id, q.strip()[:320], cursor, 50, department_id)
                directory = department_directory(db, tenant_id, actor.id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, members_path(tenant_id), "返回成员")
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        labels = {dept.id: escape(dept.name) for dept in directory.departments}
        rows = []
        for member in data.items:
            names = "、".join(labels[item] for item in member.department_ids if item in labels) or "—"
            state = MEMBER_STATES[member.status] + (" · 账号已停用" if member.account_disabled else "")
            actions = member_actions(tenant_id, member, data.viewer_membership_id, directory.departments, csrf)
            rows.append(
                f"<tr><td>{escape(member.email)}</td><td>{names}</td><td>{ROLES[member.role]}</td>"
                f"<td>{badge(state, member.status)}</td><td>{actions}</td></tr>"
            )
        path = members_path(tenant_id)
        filter_input = field("department_id", "", "hidden", str(department_id)) if department_id else ""
        filter_label = (
            ""
            if department_id is None
            else (f'<p>部门：{labels.get(department_id, "不可用")} · <a href="{path}">查看全部部门</a></p>')
        )
        search = (
            f'<form class="search" action="{path}"><label>搜索邮箱'
            f'<input name="q" value="{escape(q[:320], quote=True)}" maxlength="320"></label>'
            f'{filter_input}<button type="submit">搜索</button></form>'
        )
        table = (
            '<div class="table-wrap"><table><thead><tr><th scope="col">邮箱</th><th scope="col">部门</th>'
            '<th scope="col">角色</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>"
            if rows
            else empty("users", "没有符合条件的成员", "请检查邮箱或部门筛选条件。")
        )
        self_leave = form(path + "/leave", csrf, "", "退出企业")
        response = shell(
            "成员管理",
            f'<section><div class="row"><h2>企业成员</h2><a class="button" href="{invitations_path(tenant_id)}">'
            f'{icon("plus")}邀请员工</a></div>{filter_label}{search}{table}'
            f"{more(path, data.next_cursor, q=q, department_id=department_id)}</section>"
            f'<section class="panel leave-panel"><h2>我的成员关系</h2><p>退出企业后保留个人空间。</p>{self_leave}</section>',
            tenant_id=tenant_id, tenant_name=data.tenant_name, active="members", email=actor.email,
            description="分配部门、调整角色或交接管理员权限。",
        )
        browser_cookie(response, request, csrf)
        return response

    def save_member(request: Request, tenant_id: UUID, member_id: UUID, values: dict):
        actor = account(request)
        if values.get("status") == "removed":
            values.pop("department_ids", None)
        with auth.sessions.begin() as db:
            change_member(db, tenant_id, actor.id, member_id, parsed(MemberChange, values), request.state.request_id)
        return RedirectResponse(members_path(tenant_id), status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/members/{member_id:uuid}")
    async def edit_member(request: Request, tenant_id: UUID, member_id: UUID):
        try:
            return await run_in_threadpool(
                save_member, request, tenant_id, member_id, await posted(request, repeated="department_ids")
            )
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, members_path(tenant_id), "返回成员")

    def handoff(request: Request, tenant_id: UUID, member_id: UUID | None):
        actor = account(request)
        with auth.sessions.begin() as db:
            if member_id is None:
                leave(db, tenant_id, actor.id, request.state.request_id)
            else:
                transfer_admin(db, tenant_id, actor.id, member_id, request.state.request_id)
        return RedirectResponse("/account", status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/members/leave")
    @router.post("/{tenant_id}/members/{member_id}/transfer")
    async def finish_membership(request: Request, tenant_id: UUID, member_id: UUID | None = None):
        try:
            await posted(request)
            return await run_in_threadpool(handoff, request, tenant_id, member_id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, members_path(tenant_id), "返回成员")

    @router.get("/{tenant_id}/invitations")
    def invitation_list(request: Request, tenant_id: UUID, cursor: UUID | None = None):
        try:
            actor = account(request)
            data = invitations.for_manager(actor, tenant_id, cursor, 50)
            with auth.sessions() as db:
                directory = department_directory(db, tenant_id, actor.id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, invitations_path(tenant_id), "返回邀请")
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        path = invitations_path(tenant_id)
        rows = "".join(
            f"<tr><td>{escape(invite.email)}</td><td>{'、'.join(escape(dept.name) for dept in invite.departments) or '—'}</td>"
            f"<td>{badge(INVITATION_LABELS[invite.status], invite.status)}<br>{DELIVERY_LABELS[invite.delivery]}</td>"
            f"<td>{invite.expires_at:%Y-%m-%d %H:%M}</td><td>{invitation_actions(tenant_id, invite, csrf)}</td></tr>"
            for invite in data.items
        )
        table = (
            '<div class="table-wrap"><table><thead><tr><th scope="col">邮箱</th><th scope="col">部门</th>'
            '<th scope="col">状态</th><th scope="col">有效期（UTC）</th><th scope="col">操作</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>"
            if rows
            else empty("invitations", "暂无邀请记录", "向员工发送邀请后，可以在这里查看邮件和接受状态。")
        )
        create = form(
            path,
            csrf,
            field("email", "员工邮箱", "email", autocomplete="email")
            + department_options(directory.departments)
            + field("key", "", "hidden", str(uuid4())),
            "发送邀请",
        )
        response = shell(
            "员工邀请",
            f'<div class="columns"><section aria-label="邀请列表"><h2>邀请记录</h2>{table}{more(path, data.next_cursor)}</section>'
            f'<section class="panel"><h2>{icon("invitations")}邀请员工</h2><p>员工将通过邮箱收到邀请码，确认后加入所选部门。</p>{create}</section></div>',
            tenant_id=tenant_id, tenant_name=data.tenant_name, active="invitations", email=actor.email,
            description="查看邀请进度，重发未完成的邀请或撤回访问资格。",
        )
        browser_cookie(response, request, csrf)
        return response

    def issue(request: Request, tenant_id: UUID, values: dict):
        actor = account(request)
        allow_attempt(auth.sessions, (f"invitation:issue:{actor.id}", 20))
        invitations.issue(
            actor, tenant_id, parsed(InviteEmployee, values), submitted_key(values), request.state.request_id
        )
        return RedirectResponse(invitations_path(tenant_id), status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/invitations")
    async def create_invite(request: Request, tenant_id: UUID):
        try:
            return await run_in_threadpool(issue, request, tenant_id, await posted(request, repeated="department_ids"))
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, invitations_path(tenant_id), "返回邀请")

    def invitation_change(request: Request, tenant_id: UUID, invite_id: UUID, operation: str, values: dict):
        actor = account(request)
        if operation == "resend":
            allow_attempt(auth.sessions, (f"invitation:issue:{actor.id}", 20))
            invitations.resend_employee(actor, tenant_id, invite_id, submitted_key(values), request.state.request_id)
        elif operation == "revoke":
            invitations.revoke(actor, tenant_id, invite_id, request.state.request_id)
        else:
            raise ApiError(404, "invitation_not_found", "Invalid invitation operation")
        return RedirectResponse(invitations_path(tenant_id), status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/invitations/{invite_id}/{operation}")
    async def change_invite(request: Request, tenant_id: UUID, invite_id: UUID, operation: str):
        try:
            return await run_in_threadpool(
                invitation_change, request, tenant_id, invite_id, operation, await posted(request)
            )
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, invitations_path(tenant_id), "返回邀请")

    return router
