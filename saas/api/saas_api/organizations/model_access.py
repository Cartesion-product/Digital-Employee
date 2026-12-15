"""Enterprise and individual model permissions."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, parsed, posted
from ..auth.service import AuthService
from ..catalog import Policy, choices, set_policy
from ..errors import ApiError
from .console import badge, icon, shell
from .enterprise import enterprise_problem
from .management import get_tenant, require_member
from .members import list_members
from .models import Membership
from .portal import more


def policy_form(path, scope, options, csrf):
    custom = scope.model_codes is not None
    inherited = "企业" if isinstance(scope, Membership) else "平台"
    fields = (
        field("revision", "", "hidden", str(scope.model_revision))
        + f'<label>分配方式<select name="mode"><option value="inherit">跟随{inherited}范围</option>'
        f'<option value="custom" {"selected" if custom else ""}>仅允许勾选的模型</option></select></label>'
    )
    boxes = "".join(
        f'<label class="option model-option"><input type="checkbox" name="codes" value="{escape(m.code)}"'
        f'{" checked" if not custom or m.code in scope.model_codes else ""}><span>{escape(m.label)}'
        f'<code>{escape(m.code)}</code></span></label>' for m in options
    )
    return form(path, csrf, fields + f'<fieldset><legend>自定义范围</legend>{boxes or "暂无可分配模型"}</fieldset>',
                "保存权限")


def access_routes(auth: AuthService):
    router = APIRouter(prefix="/enterprise/{tenant_id}/models", include_in_schema=False)

    def account(request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("")
    def index(request: Request, tenant_id: UUID, q: str = "", cursor: UUID | None = None):
        path = f"/enterprise/{tenant_id}/models"
        try:
            actor = account(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                tenant = get_tenant(db, tenant_id, lock=False)
                require_member(db, tenant, actor.id, "tenant.models.manage")
                directory = list_members(db, tenant_id, actor.id, q[:320], cursor, 30)
                everyone = policy_form(path, tenant, choices(db), csrf)
                options = choices(db, tenant)
                members = {m.id: m for m in db.scalars(select(Membership).where(
                    Membership.tenant_id == tenant_id, Membership.status == "active",
                    Membership.id.in_([m.id for m in directory.items])
                ))}
                rows = ""
                for item in directory.items:
                    member = members.get(item.id)
                    if not member:
                        continue
                    custom = member.model_codes is not None
                    labels = [escape(m.label) for m in options if not custom or m.code in member.model_codes]
                    status = badge("单独设置", "pending") if custom else badge("跟随企业", "active")
                    rows += (
                        f'<tr><td>{escape(item.email)}</td><td>{status}</td><td>{"、".join(labels) or "无可用模型"}</td>'
                        f'<td><details><summary>分配模型</summary>{policy_form(f"{path}/{member.id}", member, options, csrf)}'
                        '</details></td></tr>'
                    )
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, "/account", "返回账号")
        response = shell(
            "模型权限", '<div class="columns"><section><h2>成员可用模型</h2>'
            f'<form class="search"><input name="q" value="{escape(q[:320])}" placeholder="搜索成员邮箱" aria-label="搜索成员">'
            '<button>搜索</button></form><div class="table-wrap"><table><thead><tr>'
            '<th>成员</th><th>权限来源</th><th>实际可用</th><th>操作</th></tr></thead>'
            f'<tbody>{rows or "<tr><td colspan=4>没有匹配的在职成员</td></tr>"}</tbody></table></div>'
            f'{more(path, directory.next_cursor, q=q)}</section>'
            f'<section class="panel"><h2>{icon("models")}全员范围</h2><p>跟随平台时自动包含新上架的模型。'
            f'选择自定义并取消所有勾选将暂停模型使用。</p>{everyone}</section></div>',
            active="models", tenant_id=tenant_id, tenant_name=directory.tenant_name, email=actor.email,
            description="成员权限只能在全员范围内缩小。更改在下一次企业任务调用时生效，不影响个人空间。",
        )
        browser_cookie(response, request, csrf)
        return response

    def apply(request, tenant_id, member_id, values):
        actor = account(request)
        with auth.sessions.begin() as db:
            set_policy(db, actor.id, tenant_id, member_id, parsed(Policy, values), request.state.request_id)
        return RedirectResponse(f"/enterprise/{tenant_id}/models", status_code=303, headers=HEADERS)

    @router.post("")
    @router.post("/{member_id}")
    async def save(request: Request, tenant_id: UUID, member_id: UUID | None = None):
        try:
            return await run_in_threadpool(apply, request, tenant_id, member_id, await posted(request, repeated="codes"))
        except ApiError as exc:
            return enterprise_problem(tenant_id, exc, f"/enterprise/{tenant_id}/models", "返回模型权限")

    return router
