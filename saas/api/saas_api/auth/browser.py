"""Same-origin account forms for browsers."""

from html import escape
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from ..errors import ApiError
from ..credits import balance as credit_balance, entries as credit_entries
from ..organizations.console import account_page, credits_page
from ..organizations.context import read_context
from ..web import HEAD, HEADERS
from .desktop import DesktopFlow, validate_request
from .limits import allow_attempt
from .recovery import Recovery, RecoveryMail
from .routes import client_ip, login_limit
from .schemas import Credentials, RecoveryRequest, Registration, ResetRequest
from .service import AuthService

BROWSER_COOKIE = "hermes_browser"
SESSION_COOKIE = "hermes_web"
LOGIN_DESTINATIONS = {
    "ops": "/ops/tenants",
    "models": "/ops/models",
    "new_model": "/ops/models/new",
    "calls": "/ops/calls",
    "products": "/ops/products",
    "orders": "/ops/orders",
    "reconciliation": "/ops/reconciliation",
}
DESKTOP_FORM_ERRORS = {
    "account_disabled": "此账号已停用，请联系平台运营人员。",
    "invalid_request": "请输入有效的邮箱地址和密码。",
    "invalid_credentials": "邮箱或密码错误，请重试。",
    "rate_limited": "尝试次数过多，请稍后重试。你也可以取消授权。",
    "invalid_browser_request": "表单已失效，请重新提交或取消授权。",
}


def login_destination(target: str) -> str:
    # Construct only a fixed same-origin destination from five UUIDs.
    if target.startswith("connector."):
        try:
            tenant, connector, member, department, release = map(
                UUID, target.split(".")[1:]
            )
        except ValueError:
            return "/account"
        return (
            f"/enterprise/{tenant}/connectors/{connector}/authorize?"
            f"membership_id={member}&department_id={department}&release_id={release}"
        )
    if target == "shop":
        return "/account/orders"
    return LOGIN_DESTINATIONS.get(target, "/account")


def field(
    name: str, label: str, kind: str = "text", value: str = "", autocomplete: str = ""
) -> str:
    hidden = kind == "hidden"
    hint = {"email": "请输入邮箱地址", "password": "请输入密码"}.get(kind)
    control = (
        f'<input name="{name}" type="{kind}" value="{escape(value, quote=True)}"'
        + (f' autocomplete="{autocomplete}" required' if not hidden else "")
        + (f' placeholder="{hint}"' if hint else "")
        + ">"
    )
    return control if hidden else f"<label>{label}{control}</label>"


def form(action: str, csrf: str, fields: str, label: str) -> str:
    return (
        f'<form action="{action}" method="post">'
        + field("csrf", "", "hidden", csrf)
        + fields
        + f'<button type="submit">{label}</button></form>'
    )


WEB_ERRORS = {
    **DESKTOP_FORM_ERRORS,
    "invalid_request": "请检查填写内容或链接后重试。",
    "invalid_browser_request": "页面已过期，请重新打开表单。",
    "email_already_registered": "此邮箱已注册，请登录或找回密码。",
    "rate_limited": "操作过于频繁，请稍后重试。",
    "invalid_reset": "重置链接无效或已过期，请重新申请。",
    "recovery_unavailable": "暂时无法发送重置邮件，请稍后重试。",
    "invalid_authorization": "授权链接无效，请从桌面客户端重新发起登录。",
    "invalid_redirect": "无法确认桌面客户端，请重新发起登录。",
}
PAGE_HINTS = {
    "登录": "一个账号，连接个人与企业工作空间。",
    "登录平台运营": "请使用具有平台运营权限的账号登录。",
    "授权桌面客户端": "授权后，桌面端可访问你的个人空间及获准使用的企业空间。",
    "注册": "使用常用邮箱创建 Zeroth AI 账号。",
    "找回密码": "请输入注册邮箱，我们会向该邮箱发送重置链接。",
    "重置密码": "为你的 Zeroth AI 账号设置新密码。",
    "授权完成": "请返回桌面客户端，继续打开工作空间。",
    "授权已取消": "本次登录已取消。请返回桌面客户端。",
}


def page(
    title: str, content: str, status: int = 200, *, links: str = ""
) -> HTMLResponse:
    hint = f'<p class="hint">{PAGE_HINTS[title]}</p>' if title in PAGE_HINTS else ""
    complete = title in {
        "账号已创建",
        "授权完成",
        "密码已更新",
        "邀请已接受",
        "请查收邮件",
    }
    state = '<span class="complete" aria-hidden="true">✓</span>' if complete else ""
    heading = {"登录": "登录 Zeroth AI", "注册": "创建账号"}.get(title, title)
    return HTMLResponse(
        HEAD
        + f'<title>{escape(title)} · Zeroth AI</title></head><body class="identity">'
        '<main class="entry"><div class="access">'
        '<div class="signature"><img src="/account/zeroth.svg#light" alt="">Zeroth AI</div>'
        f'{state}<h1>{escape(heading)}</h1>{hint}<div class="credentials">{content}</div>{links}'
        "</div></main></body></html>",
        status_code=status,
        headers=HEADERS,
    )


# These methods are previews only. No provider URLs, scripts or form submissions.
OTHER_METHODS = Path(__file__).with_name("providers.html").read_text(encoding="utf-8")


def sign_in(
    title: str,
    action: str,
    csrf: str,
    inputs: str,
    links: str,
    *,
    error: ApiError | None = None,
    desktop: bool = False,
) -> HTMLResponse:
    messages = DESKTOP_FORM_ERRORS if desktop else WEB_ERRORS
    notice = f'<p role="alert">{messages[error.code]}</p>' if error else ""
    submit = "登录并授权" if desktop else "登录"
    email_form = form(action, csrf, inputs, submit)
    cancel = form(action + "/cancel", csrf, "", "取消") if desktop else ""
    content = (
        '<div class="methods" role="radiogroup" aria-label="登录方式">'
        '<label><input type="radio" name="method" value="email" checked>邮箱密码</label>'
        '<label><input type="radio" name="method" value="phone">手机号验证码</label></div>'
        f'<div class="by-email">{notice}{email_form}</div>'
        '<div class="by-phone"><p>短信服务暂未开通，请使用邮箱密码登录。</p>'
        '<input type="tel" placeholder="请输入手机号" aria-label="手机号" disabled>'
        '<div class="code-row"><input placeholder="请输入验证码" aria-label="验证码" disabled>'
        '<button type="button" disabled>发送验证码</button></div>'
        f'<button type="button" disabled>{submit}</button></div>' + OTHER_METHODS
    )
    response = page(
        title,
        content,
        error.status if error else 200,
        links=f"<nav>{links}{cancel}</nav>",
    )
    if error:
        response.headers.update(error.headers or {})
    return response


def browser_cookie(response: HTMLResponse, request: Request, value: str) -> None:
    response.set_cookie(
        BROWSER_COOKIE,
        value,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        max_age=900,
    )


def problem(exc: ApiError) -> HTMLResponse:
    message = WEB_ERRORS.get(exc.code, "操作暂时无法完成，请稍后重试。")
    response = page(
        "请求未完成",
        f'<p role="alert">{message}</p><a href="/account/login">返回登录</a>',
        exc.status,
    )
    response.headers.update(exc.headers or {})
    return response


async def posted(
    request: Request, *, repeated: str | None = None, limit: int = 5
) -> dict:
    max_fields = 205 if repeated == "codes" else 25 if repeated else limit
    async with request.form(max_fields=max_fields) as data:
        fields = data.multi_items()
        body = dict(data)
        if repeated:
            body[repeated] = data.getlist(repeated)
    if len(fields) > max_fields or not all(
        isinstance(value, str) for _, value in fields
    ):
        raise ApiError(400, "invalid_browser_request", "请重新打开表单后再试。")
    cookie = request.cookies.get(BROWSER_COOKIE, "")
    if not cookie or not compare_digest(body.pop("csrf", "").encode(), cookie.encode()):
        raise ApiError(403, "invalid_browser_request", "请重新打开表单后再试。")
    return body


def parsed(model: type[BaseModel], values: dict):
    try:
        return model.model_validate(values)
    except ValidationError:
        raise ApiError(
            422, "invalid_request", "请检查邮箱、密码或链接后重试。"
        ) from None


def browser_routes(auth: AuthService, desktop: DesktopFlow) -> APIRouter:
    router = APIRouter(include_in_schema=False)
    recovery = Recovery(auth, RecoveryMail.from_env())

    def show(
        request: Request,
        title: str,
        action: str,
        inputs: str,
        button: str,
        links: str = "",
    ) -> HTMLResponse:
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        response = page(title, form(action, csrf, inputs, button), links=links)
        browser_cookie(response, request, csrf)
        return response

    def desktop_return(request: Request, value: str | None) -> str:
        if not value:
            return ""
        try:
            flow = UUID(value)
        except ValueError:
            return ""
        if desktop.can_resume(flow, request.cookies.get(BROWSER_COOKIE, "")):
            return f"/oauth/authorize/{flow}"
        return ""

    def return_link(route: str, desktop_flow: str | None = None) -> str:
        if route:
            return f'<p><a href="{route}">返回原桌面授权页继续</a></p>'
        if desktop_flow:
            return "<p>请返回原桌面授权页。如果授权已结束，请在桌面客户端重新发起登录。</p>"
        return ""

    def flow_field(route: str) -> str:
        return (
            field("desktop_flow", "", "hidden", route.rsplit("/", 1)[-1])
            if route
            else ""
        )

    def ended() -> HTMLResponse:
        return page(
            "桌面授权已结束",
            "<p>此授权已过期、已完成或无法继续。请在桌面客户端重新发起登录。</p>",
            400,
        )

    def authorize_form(
        flow: UUID, csrf: str, *, email_value: str = "", error: ApiError | None = None
    ) -> HTMLResponse:
        action = f"/oauth/authorize/{flow}"
        return sign_in(
            "授权桌面客户端",
            action,
            csrf,
            field("email", "邮箱", "email", email_value[:320], "email") + password,
            f'<a href="/account/register?desktop_flow={flow}" target="_blank" rel="noopener">创建账号</a>'
            f'<a href="/account/recover?desktop_flow={flow}" target="_blank" rel="noopener">忘记密码</a>',
            error=error,
            desktop=True,
        )

    email = field("email", "邮箱", "email", autocomplete="email")
    password = field("password", "密码", "password", autocomplete="current-password")
    new_password = field(
        "password", "新密码（至少 12 个字符）", "password", autocomplete="new-password"
    )

    @router.get("/")
    def home():
        return RedirectResponse("/account", status_code=303, headers=HEADERS)

    @router.get("/account/grain.webp")
    def grain():
        return FileResponse(
            Path(__file__).with_name("grain.webp"), media_type="image/webp"
        )

    @router.get("/account/halftone.webp")
    def halftone():
        return FileResponse(
            Path(__file__).with_name("halftone.webp"), media_type="image/webp"
        )

    @router.get("/account/zeroth.svg")
    def logo():
        return FileResponse(
            Path(__file__).with_name("zeroth.svg"), media_type="image/svg+xml"
        )

    @router.get("/account/flight.css")
    def brand_style():
        return FileResponse(
            Path(__file__).with_name("flight.css"), media_type="text/css"
        )

    @router.get("/account/flight.webp")
    def feather():
        return FileResponse(
            Path(__file__).with_name("flight.webp"), media_type="image/webp"
        )

    @router.get("/account/flight.svg")
    def flight():
        return FileResponse(
            Path(__file__).with_name("flight.svg"), media_type="image/svg+xml"
        )

    @router.get("/account/style.css")
    def account_style():
        return FileResponse(
            Path(__file__).with_name("style.css"), media_type="text/css"
        )

    @router.get("/account")
    def account(request: Request):
        try:
            account = auth.account(
                request.cookies.get(SESSION_COOKIE, ""), client="web"
            )
        except ApiError:
            return RedirectResponse("/account/login", status_code=303, headers=HEADERS)
        with auth.sessions() as db:
            context = read_context(db, account)
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        logout = form("/account/logout", csrf, "", "退出登录")
        response = account_page(account.email, context, logout)
        browser_cookie(response, request, csrf)
        return response

    @router.get("/account/credits")
    def account_credits(
        request: Request, tenant_id: UUID | None = None, cursor: UUID | None = None
    ):
        try:
            account = auth.account(
                request.cookies.get(SESSION_COOKIE, ""), client="web"
            )
            with auth.sessions() as db:
                context = read_context(db, account)
                summary = credit_balance(db, account, tenant_id)
                ledger = credit_entries(db, account, tenant_id, cursor, 50)
        except ApiError as exc:
            if exc.status == 404:
                return HTMLResponse(
                    "<h1>找不到可访问的积分空间</h1><a href='/account/credits'>返回个人积分</a>",
                    status_code=404,
                    headers=HEADERS,
                )
            return RedirectResponse("/account/login", status_code=303, headers=HEADERS)
        response = credits_page(account.email, context, summary, ledger, tenant_id)
        return response

    def login_form(
        request: Request, target: str, address: str = "", error: ApiError | None = None
    ):
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        destination = (
            field("next", "", "hidden", target)
            if login_destination(target) != "/account"
            else ""
        )
        inputs = (
            field("email", "邮箱", "email", address[:320], "email")
            + password
            + destination
        )
        response = sign_in(
            "登录平台运营" if target in LOGIN_DESTINATIONS else "登录",
            "/account/login",
            csrf,
            inputs,
            '<a href="/account/recover">忘记密码</a><span>还没有账号？ <a href="/account/register">注册账号</a></span>',
            error=error,
        )
        browser_cookie(response, request, csrf)
        return response

    @router.get("/account/login")
    def login_page(request: Request):
        return login_form(request, request.query_params.get("next", ""))

    @router.get("/account/register")
    def register_page(request: Request, desktop_flow: str | None = None):
        route = desktop_return(request, desktop_flow)
        links = return_link(route) or '<nav><a href="/account/login">已有账号</a></nav>'
        return show(
            request,
            "注册",
            "/account/register",
            email + new_password + flow_field(route),
            "创建账号",
            links,
        )

    @router.get("/account/recover")
    def recovery_page(request: Request, desktop_flow: str | None = None):
        route = desktop_return(request, desktop_flow)
        return show(
            request,
            "找回密码",
            "/account/recover",
            email + flow_field(route),
            "发送重置链接",
            return_link(route) or '<nav><a href="/account/login">返回登录</a></nav>',
        )

    @router.get("/account/reset")
    def reset_page(request: Request, token: str = "", desktop_flow: str | None = None):
        try:
            parsed(ResetRequest, {"token": token, "password": "placeholder password"})
        except ApiError as exc:
            return problem(exc)
        route = desktop_return(request, desktop_flow)
        return show(
            request,
            "重置密码",
            "/account/reset",
            field("token", "", "hidden", token) + new_password + flow_field(route),
            "更新密码",
            return_link(route),
        )

    @router.get("/oauth/authorize")
    def authorize(
        request: Request,
        client_id: str = "",
        redirect_uri: str = "",
        state: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "",
    ):
        try:
            validate_request(
                client_id, redirect_uri, state, code_challenge, code_challenge_method
            )
            allow_attempt(auth.sessions, (f"authorize:ip:{client_ip(request)}", 30))
        except ApiError as exc:
            message = WEB_ERRORS[exc.code]
            response = page(
                "无法发起授权", f'<p role="alert">{message}</p>', exc.status
            )
            response.headers.update(exc.headers or {})
            return response
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        flow = desktop.begin(redirect_uri, state, code_challenge, csrf)
        response = authorize_form(flow, csrf)
        browser_cookie(response, request, csrf)
        return response

    @router.get("/oauth/authorize/{flow}")
    def resume(request: Request, flow: UUID):
        csrf = request.cookies.get(BROWSER_COOKIE, "")
        return authorize_form(flow, csrf) if desktop.can_resume(flow, csrf) else ended()

    def submit(request: Request, operation: str, values: dict[str, str]):
        desktop_flow = values.get("desktop_flow")
        route = desktop_return(request, desktop_flow)
        try:
            if operation == "login":
                credentials = parsed(Credentials, values)
                login_limit(auth, request, credentials.email)
                tokens = auth.login(credentials, client="web")
                destination = login_destination(values.get("next", ""))
                response = RedirectResponse(
                    destination, status_code=303, headers=HEADERS
                )
                response.set_cookie(
                    SESSION_COOKIE,
                    tokens.access_token,
                    httponly=True,
                    secure=request.url.scheme == "https",
                    samesite="lax",
                    max_age=900,
                )
                return response
            if operation == "register":
                allow_attempt(auth.sessions, (f"register:ip:{client_ip(request)}", 15))
                auth.register(parsed(Registration, values))
                if desktop_flow:
                    return page("账号已创建", return_link(route, desktop_flow))
                return RedirectResponse(
                    "/account/login", status_code=303, headers=HEADERS
                )
            if operation == "logout":
                token = request.cookies.get(SESSION_COOKIE, "")
                auth.logout(token, client="web")
                response = page("已退出", '<a href="/account/login">重新登录</a>')
                response.delete_cookie(SESSION_COOKIE)
                return response
            if operation == "recover":
                email_address = parsed(RecoveryRequest, values).email
                allow_attempt(
                    auth.sessions,
                    (f"recovery:ip:{client_ip(request)}", 12),
                    (f"recovery:account:{email_address}", 3),
                )
                if route:
                    recovery.request_reset(
                        email_address, desktop_flow=UUID(route.rsplit("/", 1)[-1])
                    )
                else:
                    recovery.request_reset(email_address)
                return page(
                    "请查收邮件",
                    "<p>如果这个邮箱已注册，我们会发送密码重置链接。</p>"
                    + return_link(route, desktop_flow),
                )
            if operation == "reset":
                allow_attempt(auth.sessions, (f"reset:ip:{client_ip(request)}", 15))
                reset = parsed(ResetRequest, values)
                recovery.apply_reset(reset.token, reset.password)
                return page(
                    "密码已更新",
                    return_link(route, desktop_flow)
                    or '<a href="/account/login">使用新密码登录</a>',
                )
            raise ApiError(404, "not_found", "页面不存在")
        except ApiError as exc:
            if operation == "login" and exc.code in WEB_ERRORS:
                return login_form(
                    request, values.get("next", ""), values.get("email", ""), exc
                )
            return problem(exc)

    @router.post("/account/{operation}")
    async def submit_form(request: Request, operation: str):
        try:
            return await run_in_threadpool(
                submit, request, operation, await posted(request)
            )
        except ApiError as exc:
            return problem(exc)

    def deliver(request: Request, flow: UUID, values: dict[str, str], cancel: bool):
        credentials = None if cancel else parsed(Credentials, values)
        if credentials is not None:
            login_limit(auth, request, credentials.email)
        callback = desktop.finish(flow, request.cookies[BROWSER_COOKIE], credentials)
        title = "授权已取消" if cancel else "授权完成"
        return page(
            title,
            f'<a class="button" href="{escape(callback, quote=True)}">返回桌面客户端</a>',
        )

    @router.post("/oauth/authorize/{flow}")
    @router.post("/oauth/authorize/{flow}/cancel", name="cancel_desktop_authorization")
    async def complete_authorize(request: Request, flow: UUID):
        values = {}
        csrf = request.cookies.get(BROWSER_COOKIE, "")
        if not await run_in_threadpool(desktop.can_resume, flow, csrf):
            return ended()
        try:
            values = await posted(request)
            return await run_in_threadpool(
                deliver, request, flow, values, request.url.path.endswith("/cancel")
            )
        except ApiError as exc:
            if exc.code in DESKTOP_FORM_ERRORS and await run_in_threadpool(
                desktop.can_resume, flow, csrf
            ):
                return authorize_form(
                    flow, csrf, email_value=values.get("email", ""), error=exc
                )
            if exc.code == "invalid_authorization" or exc.code in DESKTOP_FORM_ERRORS:
                return ended()
            raise

    return router
