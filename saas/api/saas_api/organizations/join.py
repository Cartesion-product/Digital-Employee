"""Same-origin invitation form for employees and administrators."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, SESSION_COOKIE, browser_cookie, field, form, page, parsed, posted
from ..auth.limits import allow_attempt
from ..auth.service import AuthService
from ..errors import ApiError
from .invitations import InvitationCode, Invitations

ERRORS = {
    "invalid_request": "请检查邮件中的邀请码。",
    "invitation_not_found": "邀请码无效，或邀请邮箱与当前登录账号不同。",
    "invitation_unavailable": "邀请已过期或被撤销。请联系企业管理员。",
    "tenant_unavailable": "该企业已停用。",
    "active_membership_exists": "当前账号已加入一家企业。",
    "department_unavailable": "邀请中的部门已变更。请联系企业管理员。",
    "rate_limited": "尝试次数过多，请稍后重试。",
}


def invitation_routes(auth: AuthService, invitations: Invitations) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def signin():
        return page(
            "接受企业邀请",
            "<p>请用收到邀请的邮箱登录，然后返回此页输入邮件中的邀请码。</p>"
            '<nav><a href="/account/login">登录</a><a href="/account/register">注册</a></nav>',
            401,
        )

    def get_account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get("/join")
    def join(request: Request):
        try:
            account = get_account(request)
        except ApiError:
            return signin()
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        fields = field("code", "邀请码", autocomplete="one-time-code")
        response = page(
            "接受企业邀请",
            f"<p>当前账号：{escape(account.email)}</p>"
            + form("/join", csrf, fields, "查看邀请")
            + '<p><a href="/account">返回账号页</a></p>',
        )
        browser_cookie(response, request, csrf)
        return response

    def submit(request: Request, values: dict[str, str]):
        try:
            account = get_account(request)
        except ApiError:
            return signin()
        allow_attempt(auth.sessions, (f"invitation:redeem:{account.id}", 20))
        code = parsed(InvitationCode, values).code
        accept = values.get("accept")
        if accept:
            try:
                invite_id = UUID(accept)
            except ValueError:
                raise ApiError(422, "invalid_request", "Invalid invitation") from None
            invitation = invitations.accept(account, invite_id, code, request.state.request_id)
        else:
            invitation = invitations.preview(account, code)
        employer = escape(invitation.tenant_name)
        if invitation.status == "accepted":
            return page("邀请已接受", f'<p>{employer}</p><p><a href="/account">查看我的空间</a></p>')
        role = "企业管理员" if invitation.role == "admin" else "员工"
        departments = "、".join(escape(item.name) for item in invitation.departments)
        inputs = field("code", "", "hidden", code) + field("accept", "", "hidden", str(invitation.id))
        return page(
            "确认加入企业",
            f"<p>{employer} · {role}</p><p>当前账号：{escape(account.email)}</p>"
            + (f"<p>部门：{departments}</p>" if departments else "")
            + form("/join", request.cookies[BROWSER_COOKIE], inputs, "接受邀请")
            + '<p><a href="/join">返回</a></p>',
        )

    @router.post("/join")
    async def submit_join(request: Request):
        try:
            return await run_in_threadpool(submit, request, await posted(request))
        except ApiError as exc:
            message = ERRORS.get(exc.code) or "邀请暂时无法处理，请重试。"
            response = page(
                "邀请未完成", f'<p role="alert">{message}</p><p><a href="/join">返回邀请页</a></p>', exc.status
            )
            response.headers.update(exc.headers or {})
            return response

    return router
