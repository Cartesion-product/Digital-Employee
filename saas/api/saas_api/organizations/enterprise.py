"""Same-origin administration for enterprise departments."""

from html import escape
from decimal import Decimal, InvalidOperation
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, parsed, posted
from ..auth.service import AuthService
from ..errors import ApiError
from .departments import (
    DepartmentChange,
    DepartmentRow,
    NewDepartment,
    change_department,
    create_department,
    department_directory,
)
from .console import badge, empty, icon, metrics, shell
from ..credits import points_to_units, units_to_points
from ..quotas import QuotaPolicyChange, quota_directory, set_quota_policy

ENTERPRISE_ERRORS = {
    "policy_changed": "权限已变更，请刷新后重新设置。",
    "model_denied": "只能分配上级范围内已上架的模型。",
    "department_cycle": "该调整会形成循环层级，请选择其他上级部门。",
    "department_has_releases": "请在部门表格中打开已发布助手，逐个撤回对应版本后再停用部门。",
    "department_in_use": "请先迁移现有成员或子部门，并撤回该部门的待处理邀请。",
    "department_name_exists": "同一上级部门下已有此名称。",
    "invalid_parent_department": "请选择本企业仍在使用的上级部门。",
    "tenant_permission_denied": "当前账号没有管理此企业的权限。",
    "tenant_not_found": "找不到该企业。",
    "invalid_browser_request": "表单已失效，请重新打开页面。",
    "last_tenant_admin": "请先把管理员角色交接给其他有效成员。",
    "quota_policy_changed": "此额度已被其他管理员调整，请刷新后重试。",
    "quota_exceeded": "本月额度不足，请联系企业管理员。",
    "invalid_admin_successor": "请选择另一位正常在职的企业成员。",
    "membership_not_found": "找不到此成员。",
    "membership_inactive": "该成员已退出或被移除。",
    "invitation_mail_unavailable": "邮件服务暂不可用，请稍后重试。",
    "invitation_sending": "邮件正在发送，请稍后刷新。",
    "invitation_cannot_resend": "此邀请已接受、已撤回或企业已停用。",
    "idempotency_conflict": "请重新打开邀请表单。",
}


def department_path(tenant_id: UUID) -> str:
    return f"/enterprise/{tenant_id}/departments"


def members_path(tenant_id: UUID) -> str:
    return f"/enterprise/{tenant_id}/members"


def invitations_path(tenant_id: UUID) -> str:
    return f"/enterprise/{tenant_id}/invitations"


def limits_path(tenant_id: UUID) -> str:
    return f"/enterprise/{tenant_id}/limits"


def quota_points(units: int | None) -> str:
    if units is None:
        return ""
    return format(units_to_points(units), "f")


def quota_row(tenant_id: UUID, scope, csrf: str) -> str:
    scope_id_name = "department_id" if scope.scope_type == "department" else "membership_id"
    scope_id = str(scope.scope_id) if scope.scope_id else ""
    scope_id_field = f'<input type="hidden" name="{scope_id_name}" value="{scope_id}">'
    limit = "不限" if scope.monthly_limit_units is None else f"{quota_points(scope.monthly_limit_units)} 分"
    available = "不限" if scope.available_units is None else f"{quota_points(scope.available_units)} 分"
    revision = f'<input type="hidden" name="expected_revision" value="{scope.revision}">'
    type_field = f'<input type="hidden" name="scope_type" value="{scope.scope_type}">'
    value = quota_points(scope.monthly_limit_units)
    editor = (
        f'<form class="quota-editor" action="{limits_path(tenant_id)}" method="post">'
        f'<input type="hidden" name="csrf" value="{escape(csrf, quote=True)}">'
        f"{type_field}{scope_id_field}{revision}"
        '<label>每月上限（积分，留空表示不限）'
        f'<input type="number" name="monthly_limit" min="0" step="0.0001" inputmode="decimal" '
        f'aria-label="{escape(scope.name, quote=True)}每月上限" value="{escape(value, quote=True)}"></label>'
        '<button type="submit">保存额度</button></form>'
    )
    return (
        f'<tr><th scope="row">{escape(scope.name)}<small>{scope.scope_type}</small></th>'
        f"<td>{limit}</td><td>{quota_points(scope.used_units)} 分</td>"
        f"<td>{quota_points(scope.reserved_units)} 分</td><td>{available}</td><td>{editor}</td></tr>"
    )


def enterprise_problem(tenant_id: UUID, exc: ApiError, path: str, label: str):
    if exc.status == 401:
        return RedirectResponse("/account/login", status_code=303, headers=HEADERS)
    message = ENTERPRISE_ERRORS.get(exc.code, "操作未完成，请检查填写内容后重试。")
    return shell(
        "请求未完成",
        f'<p role="alert">{message}</p><p><a href="{path}">{label}</a></p>',
        exc.status, tenant_id=tenant_id,
    )


def parent_field(departments: list[DepartmentRow], *, selected: UUID | None = None, editing: UUID | None = None):
    current = " selected" if selected is None else ""
    choices = f'<option value=""{current}>无上级部门</option>'
    for department in departments:
        if department.id != editing and (department.active or department.id == selected):
            current = " selected" if department.id == selected else ""
            choices += f'<option value="{department.id}"{current}>{escape(department.name)}</option>'
    return f'<label>上级部门<select name="parent_id">{choices}</select></label>'


def department_table(tenant_id: UUID, departments: list[DepartmentRow], csrf: str) -> str:
    if not departments:
        return empty("departments", "尚未创建部门", "创建首个部门后，就能按部门分配员工。")
    by_id = {dept.id: dept.name for dept in departments}
    rows = []
    for dept in departments:
        parent = by_id.get(dept.parent_id, "—")
        state = "正常" if dept.active else "已停用"
        label = "停用部门" if dept.active else "恢复部门"
        path = f"{department_path(tenant_id)}/{dept.id}"
        edit = form(
            path,
            csrf,
            field("name", "部门名称", value=dept.name)
            + parent_field(departments, selected=dept.parent_id, editing=dept.id),
            "保存部门",
        )
        change = form(path, csrf, field("active", "", "hidden", "false" if dept.active else "true"), label)
        members = (
            f'<a href="{members_path(tenant_id)}?department_id={dept.id}">{dept.member_count}</a>'
            if dept.member_count
            else "0"
        )
        pending = (
            f'<a href="{invitations_path(tenant_id)}">{dept.pending_invitation_count}</a>'
            if dept.pending_invitation_count
            else "0"
        )
        published = (
            f'<a href="/enterprise/{tenant_id}/releases?department_id={dept.id}">{dept.published_agent_count}</a>'
            if dept.published_agent_count else "0"
        )
        rows.append(
            f"<tr><td>{escape(dept.name)}</td><td>{escape(parent)}</td><td>{badge(state, 'active' if dept.active else 'suspended')}</td>"
            f"<td>{members}</td><td>{pending}</td><td>{published}</td>"
            f"<td><details><summary>编辑</summary>{edit}{change}</details></td></tr>"
        )
    return (
        '<div class="table-wrap"><table><thead><tr><th scope="col">部门</th><th scope="col">上级部门</th>'
        '<th scope="col">状态</th><th scope="col">有效成员</th><th scope="col">待处理邀请</th><th scope="col">已发布助手</th><th scope="col">操作</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def enterprise_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/enterprise", include_in_schema=False)

    def account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("/{tenant_id}")
    def home(tenant_id: UUID):
        return RedirectResponse(department_path(tenant_id), status_code=303, headers=HEADERS)

    @router.get("/{tenant_id}/limits")
    def limits(request: Request, tenant_id: UUID):
        try:
            actor = account(request)
            with auth.sessions() as db:
                directory = quota_directory(db, tenant_id, actor.id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, limits_path(tenant_id), "返回额度管理")
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        rows = "".join(quota_row(tenant_id, scope, csrf) for scope in directory.scopes)
        notice = (
            '<p class="quiet">每月按 UTC 自然月统计。留空表示不设上限，填写 0 会阻止新请求。'
            '降低上限不会取消已经成功的用量或在途预占，额度不足时新请求会被拒绝。</p>'
        )
        table = (
            '<div class="table-wrap"><table class="quota-table"><thead><tr>'
            '<th scope="col">适用范围</th><th scope="col">每月上限</th><th scope="col">已结算</th>'
            '<th scope="col">在途预占</th><th scope="col">可用额度</th><th scope="col">设置上限</th>'
            f"</tr></thead><tbody>{rows}</tbody></table></div>"
        )
        response = shell(
            "额度管理",
            f"{notice}<p>统计周期 {directory.cycle_start:%Y-%m-%d} 至 {directory.cycle_end:%Y-%m-%d} UTC。</p>{table}",
            tenant_id=tenant_id,
            tenant_name=directory.tenant_name,
            active="limits",
            email=actor.email,
            description="为企业、部门和员工分别设置共享积分上限。企业池余额仍是所有适用额度的总资金来源。",
        )
        browser_cookie(response, request, csrf)
        return response

    def save_limit(request: Request, tenant_id: UUID, values: dict[str, str]):
        actor = account(request)
        raw = values.pop("monthly_limit", "").strip()
        try:
            amount = None if not raw else Decimal(raw)
            if amount is not None and (not amount.is_finite() or amount < 0):
                raise ValueError
            units = 0 if amount == 0 else points_to_units(amount) if amount is not None else None
            body = QuotaPolicyChange.model_validate(
                {
                    "scope_type": values.get("scope_type"),
                    "department_id": values.get("department_id") or None,
                    "membership_id": values.get("membership_id") or None,
                    "monthly_limit_units": units,
                    "expected_revision": values.get("expected_revision"),
                }
            )
        except (InvalidOperation, ValueError, TypeError):
            raise ApiError(422, "invalid_request", "Enter a non-negative amount with at most four decimal places") from None
        with auth.sessions.begin() as db:
            set_quota_policy(db, tenant_id, actor.id, body, request.state.request_id)
        return RedirectResponse(limits_path(tenant_id), status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/limits")
    async def update_limits(request: Request, tenant_id: UUID):
        try:
            values = await posted(request)
            return await run_in_threadpool(save_limit, request, tenant_id, values)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, limits_path(tenant_id), "返回额度管理")

    @router.get("/{tenant_id}/departments")
    def departments(request: Request, tenant_id: UUID):
        try:
            actor = account(request)
            with auth.sessions() as db:
                directory = department_directory(db, tenant_id, actor.id)
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, department_path(tenant_id), "返回部门")
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        table = department_table(tenant_id, directory.departments, csrf)
        create = form(
            department_path(tenant_id),
            csrf,
            field("name", "部门名称") + parent_field(directory.departments),
            "创建部门",
        )
        active = sum(dept.active for dept in directory.departments)
        stats = metrics(
            ("departments", "部门总数", len(directory.departments)), ("active", "启用中", active),
            ("pause", "已停用", len(directory.departments) - active),
        )
        response = shell(
            "部门管理",
            stats + f'<div class="columns"><section aria-label="部门列表"><h2>组织架构</h2>{table}</section>'
            f'<section class="panel"><h2>{icon("plus")}新建部门</h2><p>不指定上级时，部门将建在企业根目录下。</p>{create}</section></div>',
            tenant_id=tenant_id, tenant_name=directory.tenant_name, active="departments", email=actor.email,
            description="管理部门层级，查看在职成员和待处理邀请。",
        )
        browser_cookie(response, request, csrf)
        return response

    def save(request: Request, tenant_id: UUID, department_id: UUID | None, values: dict[str, str]):
        actor = account(request)
        if values.get("parent_id") == "":
            values["parent_id"] = None
        with auth.sessions.begin() as db:
            if department_id is None:
                create_department(db, tenant_id, actor.id, parsed(NewDepartment, values), request.state.request_id)
            else:
                change_department(
                    db,
                    tenant_id,
                    actor.id,
                    department_id,
                    parsed(DepartmentChange, values),
                    request.state.request_id,
                )
        return RedirectResponse(department_path(tenant_id), status_code=303, headers=HEADERS)

    @router.post("/{tenant_id}/departments")
    @router.post("/{tenant_id}/departments/{department_id}")
    async def save_department(request: Request, tenant_id: UUID, department_id: UUID | None = None):
        try:
            return await run_in_threadpool(save, request, tenant_id, department_id, await posted(request))
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, department_path(tenant_id), "返回部门")

    return router
