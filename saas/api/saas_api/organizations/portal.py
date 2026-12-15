"""Same-origin platform operations portal."""

from html import escape
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, parsed, posted
from ..auth.service import AuthService
from ..errors import ApiError
from .management import TenantStatus, change_tenant_status
from .platform import OpenTenant, PlatformTenants

TENANTS = "/ops/tenants"
LABELS = {"active": "正常", "suspended": "已停用"}
INVITATION_LABELS = {"pending": "待接受", "accepted": "已接受", "revoked": "已撤销", "expired": "已过期"}
DELIVERY_LABELS = {"pending": "待发送", "sent": "已发送", "failed": "发送失败"}
OPERATION_ERRORS = {
    "invalid_request": "请核对企业名称与管理员邮箱。",
    "invitation_mail_unavailable": "邮件服务暂不可用，请稍后重试。",
    "idempotency_conflict": "此表单已用于其他企业，请打开新表单。",
    "tenant_not_found": "找不到此企业。",
    "invalid_browser_request": "表单已失效，请重新打开页面。",
}


def shell(title: str, content: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{title} · Hermes</title><link rel="stylesheet" href="/ops/style.css">'
        '</head><body><header><a class="brand" href="/ops">Hermes 运营</a>'
        '<nav aria-label="主导航"><a href="/ops/tenants">企业</a><a href="/account">我的账号</a></nav>'
        f"</header><main><h1>{title}</h1>{content}</main></body></html>",
        status_code=status,
        headers=HEADERS,
    )


def problem(exc: ApiError):
    if exc.status == 401:
        return RedirectResponse("/account/login?next=ops", status_code=303, headers=HEADERS)
    fallback = "当前账号没有平台运营权限。" if exc.status == 403 else "操作未完成，请重试。"
    message = OPERATION_ERRORS.get(exc.code, fallback)
    return shell(
        "请求未完成", f'<p role="alert">{message}</p><p><a href="/ops/tenants">返回企业列表</a></p>', exc.status
    )


def portal_routes(auth: AuthService, tenants: PlatformTenants) -> APIRouter:
    router = APIRouter(prefix="/ops", include_in_schema=False)

    def account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("/style.css")
    def style():
        return FileResponse(Path(__file__).with_name("portal.css"), media_type="text/css")

    @router.get("")
    def home():
        return RedirectResponse(TENANTS, status_code=303, headers=HEADERS)

    @router.get("/tenants")
    def index(request: Request, q: str = "", cursor: UUID | None = None):
        try:
            items = tenants.list(account(request).id, q.strip()[:160], cursor, 50)
        except ApiError as exc:
            return problem(exc)
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        rows = "".join(
            f'<tr><td><a href="{TENANTS}/{item.id}">{escape(item.name)}</a></td>'
            f'<td><span class="state">{LABELS[item.status]}</span></td>'
            f"<td>{item.created_at:%Y-%m-%d}</td></tr>"
            for item in items.items
        )
        table = (
            '<div class="table-wrap"><table><thead><tr><th scope="col">企业</th>'
            '<th scope="col">状态</th><th scope="col">创建日期（UTC）</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>"
            if rows
            else '<p class="quiet">没有符合条件的企业。</p>'
        )
        pagination = ""
        if items.next_cursor:
            query = escape(urlencode({"q": q, "cursor": str(items.next_cursor)}), quote=True)
            pagination = f'<a class="next" href="{TENANTS}?{query}">下一页</a>'
        search = (
            f'<form class="search" action="{TENANTS}" method="get"><label>搜索企业'
            f'<input name="q" value="{escape(q[:160], quote=True)}" maxlength="160"></label>'
            '<button type="submit">搜索</button></form>'
        )
        create = form(
            TENANTS,
            csrf,
            field("name", "企业名称")
            + field("email", "首位管理员邮箱", "email", autocomplete="email")
            + field("key", "", "hidden", str(uuid4())),
            "开通并邀请",
        )
        response = shell(
            "企业",
            f'<div class="columns"><section aria-label="企业列表">{search}{table}{pagination}</section>'
            f'<section class="panel"><h2>开通企业</h2>{create}</section></div>',
        )
        browser_cookie(response, request, csrf)
        return response

    def open_enterprise(request: Request, values: dict[str, str]):
        actor = account(request)
        body = parsed(OpenTenant, values)
        try:
            key = str(UUID(values.get("key", "")))
        except ValueError:
            raise ApiError(422, "invalid_request", "Invalid form request") from None
        enterprise = tenants.open(actor, body, key, request.state.request_id)
        return RedirectResponse(f"{TENANTS}/{enterprise.id}", status_code=303, headers=HEADERS)

    @router.post("/tenants")
    async def create(request: Request):
        try:
            return await run_in_threadpool(open_enterprise, request, await posted(request))
        except ApiError as exc:
            return problem(exc)

    @router.get("/tenants/{tenant_id}")
    def detail(request: Request, tenant_id: UUID):
        try:
            tenant = tenants.detail(account(request).id, tenant_id)
        except ApiError as exc:
            return problem(exc)
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        info = (
            f"<dl><div><dt>状态</dt><dd>{LABELS[tenant.status]}</dd></div>"
            f"<div><dt>企业编号</dt><dd><code>{tenant.id}</code></dd></div>"
            f"<div><dt>有效成员</dt><dd>{tenant.member_count}</dd></div>"
            f"<div><dt>创建日期（UTC）</dt><dd>{tenant.created_at:%Y-%m-%d}</dd></div></dl>"
        )
        offer = tenant.first_admin_invitation
        invite = (
            f"<p>{escape(tenant.first_admin_email)} · {INVITATION_LABELS[offer.status]} · {DELIVERY_LABELS[offer.delivery]}</p>"
            f'<p class="quiet">有效期至 {offer.expires_at:%Y-%m-%d %H:%M} UTC</p>'
            if offer and tenant.first_admin_email
            else '<p class="quiet">暂无管理员邀请记录。</p>'
        )
        upcoming = "suspended" if tenant.status == "active" else "active"
        label = "停用企业" if upcoming == "suspended" else "恢复企业"
        status = form(f"{TENANTS}/{tenant_id}/status", csrf, field("status", "", "hidden", upcoming), label)
        response = shell(
            escape(tenant.name),
            f'<p><a href="{TENANTS}">返回企业列表</a></p>{info}'
            f'<section class="panel"><h2>首位管理员</h2>{invite}</section>'
            '<section class="panel"><h2>企业状态</h2>'
            f"<p>停用会暂停本企业的在线权限。成员的个人空间和其他企业可继续使用。</p>{status}</section>",
        )
        browser_cookie(response, request, csrf)
        return response

    def change_status(request: Request, tenant_id: UUID, body: dict[str, str]):
        actor = account(request)
        with auth.sessions.begin() as db:
            change_tenant_status(db, tenant_id, actor.id, parsed(TenantStatus, body), request.state.request_id)
        return RedirectResponse(f"{TENANTS}/{tenant_id}", status_code=303, headers=HEADERS)

    @router.post("/tenants/{tenant_id}/status")
    async def status(request: Request, tenant_id: UUID):
        try:
            return await run_in_threadpool(change_status, request, tenant_id, await posted(request))
        except ApiError as exc:
            return problem(exc)

    return router
