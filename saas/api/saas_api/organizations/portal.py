"""Same-origin platform operations portal."""

from html import escape
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlencode
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, parsed, posted
from ..auth.service import AuthService
from ..errors import ApiError
from .console import badge, empty, icon, metrics, shell
from .management import TenantStatus, change_tenant_status
from .platform import OpenTenant, PlatformTenants
from .platform_accounts import UserStatus, change_user_status, list_users, platform_audit

TENANTS = "/ops/tenants"
USERS = "/ops/users"
AUDIT = "/ops/audit"
LABELS = {"active": "正常", "suspended": "已停用"}
INVITATION_LABELS = {"pending": "待接受", "accepted": "已接受", "revoked": "已撤销", "expired": "已过期"}
DELIVERY_LABELS = {"pending": "待发送", "sent": "已发送", "failed": "发送失败"}
AUDIT_LABELS = {
    "connector.authorized": "员工授权连接",
    "connector.proxy_configured": "配置企业代理",
    "connector.revoked": "员工撤销连接授权",
    "connector.membership_revoked": "成员变更撤销连接授权",
    "connector.upstream_denied": "客户系统拒绝授权",
    "connector.called": "调用企业工具",
    "connector.tools_listed": "读取企业工具",
    "connector.failed": "企业工具调用失败",
    "connector.denied": "企业连接访问被拒",
    "platform.operator_initialized": "初始化运营账号",
    "tenant.created": "开通企业",
    "tenant.suspended": "停用企业",
    "tenant.resumed": "恢复企业",
    "account.disabled": "停用账号",
    "account.enabled": "恢复账号",
    "invitation.created": "创建邀请",
    "invitation.resent": "重发邀请",
    "model.created": "添加模型",
    "model.enable": "上架模型",
    "model.disable": "下架模型",
    "model.default": "设为默认模型",
    "release.published": "发布助手版本",
    "release.withdrawn": "撤回助手版本",
    "release.downloaded": "下载助手配置包",
    "model.rate_saved": "保存模型费率",
    "model.renamed": "修改模型名称",
    "model.configured": "更新模型配置",
    "model.call_viewed": "查看模型调用原文",
    "model.call_usage_reconciled": "按核实用量结算模型调用",
    "model.call_reservation_released": "确认未发送并释放预占",
    "product.created": "创建商品草稿",
    "product.draft_updated": "编辑商品草稿",
    "product.revised": "创建商品新版本",
    "product.published": "发布商品版本",
    "product.disabled": "下架商品版本",
    "refund.review.opened": "登记退款核对",
    "refund.review.reversed": "确认退款并冲正积分",
    "refund.review.rejected": "驳回退款核对",
    "order.fulfillment_retried": "重试订单权益发放",
}
OPERATION_ERRORS = {
    "invalid_request": "请核对企业名称与管理员邮箱。",
    "invitation_mail_unavailable": "邮件服务暂不可用，请稍后重试。",
    "idempotency_conflict": "此表单已用于其他企业，请打开新表单。",
    "tenant_not_found": "找不到此企业。",
    "invalid_browser_request": "表单已失效，请重新打开页面。",
    "invitation_cannot_resend": "该邀请已接受、已撤销或企业已停用。",
    "invitation_sending": "邮件正在发送，请稍后刷新查看结果。",
    "operator_protected": "运营账号不能在此处停用。",
    "user_not_found": "找不到此账号。",
    "call_missing": "没有找到这次模型调用。",
    "call_already_resolved": "这次模型调用已完成核对，不能重复处理。",
    "invalid_usage": "请输入有效的输入和输出 Token 数量。",
    "reservation_overage": "实际用量超过预占额度，当前没有补扣。预占仍保留待核对，请核实上游账单后再提交。",
    "release_confirmation_required": "只有确认请求从未发送到上游时才能释放预占。",
    "reservation_unavailable": "积分预占记录不可用，请保留当前状态并检查调用详情。",
    "rate_snapshot_missing": "缺少这次请求的费率快照，当前未结算。",
    "vault_unavailable": "无法读取原文，请检查服务端数据加密密钥。",
    "refund_external_conflict": "渠道退款编号已经用于另一笔退款记录。",
    "partial_refund_requires_review": "部分退款只能保留人工核对状态，系统不会自动撤销积分。",
    "membership_refund_requires_review": "会员退款需要人工核对，系统不会自动撤销会员或周期赠分。",
    "refund_fulfillment_inconsistent": "发放数据无法确认完整，系统不会自动撤销积分。",
    "refund_review_pending": "订单在退款核对中或已退款，不能重试发放。",
    "benefit_exists": "已有发放流水或会员周期，不能重复发放。",
    "payment_not_confirmed": "缺少有效付款收据，不能重试发放。",
    "review_reason_required": "请填写 1 至 300 字的核对说明。",
    "preview_required": "请先预览并确认本次结算差额。",
    "call_in_progress": "请求仍在进行中，结束前不能结算或释放预占。",
    "fulfillment_not_retryable": "此订单不是待核对发放状态，不能重复重试。",
    "order_not_found": "找不到此订单或发放记录。",
    "credit_already_consumed": "积分批次已经消费、预占或无法完整冲正。",
}


def problem(exc: ApiError, *, target="ops"):
    if exc.status == 401:
        return RedirectResponse(f"/account/login?next={target}", status_code=303, headers=HEADERS)
    fallback = "当前账号没有平台运营权限。" if exc.status == 403 else "操作未完成，请重试。"
    message = OPERATION_ERRORS.get(exc.code, fallback)
    back = '<a href="/account">返回账号设置</a>' if exc.status == 403 else '<a href="/ops/tenants">返回企业列表</a>'
    if target in {"reconciliation", "calls"} and exc.status != 403:
        back = '<a href="/ops/reconciliation">返回运营对账</a>'
    return shell("请求未完成", f'<p role="alert">{message}</p><p>{back}</p>', exc.status)


def more(path: str, cursor: UUID | None, **filters) -> str:
    if cursor is None:
        return ""
    values = {name: value for name, value in filters.items() if value}
    query = escape(urlencode({**values, "cursor": str(cursor)}), quote=True)
    return f'<a class="next" href="{path}?{query}">下一页</a>'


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
            actor = account(request)
            items = tenants.list(actor.id, q.strip()[:160], cursor, 50)
            overview = tenants.overview(actor.id, items)
        except ApiError as exc:
            return problem(exc)
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        rows = ""
        for item in items.items:
            invitation = overview.invitations.get(item.id)
            invite_label = INVITATION_LABELS.get(invitation, DELIVERY_LABELS.get(invitation, "—"))
            rows += (
                f'<tr><td><a href="{TENANTS}/{item.id}">{escape(item.name)}</a><code>{item.id}</code></td>'
                f'<td>{badge(LABELS[item.status], item.status)}</td><td>{invite_label}</td>'
                f'<td>{item.created_at:%Y-%m-%d}</td><td><a href="{TENANTS}/{item.id}">详情 →</a></td></tr>'
            )
        if not rows:
            message = (
                empty("tenants", "没有符合条件的企业", "请更换搜索词，或清除筛选条件。")
                if q or cursor else empty("tenants", "尚未开通企业", "开通企业后，可在这里跟踪管理员邀请和企业状态。")
            )
            rows = f'<tr><td colspan="5">{message}</td></tr>'
        table = (
            '<div class="table-wrap"><table><thead><tr><th>企业名称与编号</th><th>状态</th>'
            '<th>管理员邀请</th><th>创建日期（UTC）</th><th>操作</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>"
        )
        overview_bar = metrics(
            ("tenants", "企业总数", overview.total), ("active", "正常运营", overview.active),
            ("pause", "已停用", overview.total - overview.active),
        )
        pagination = more(TENANTS, items.next_cursor, q=q)
        reset = f'<a href="{TENANTS}">清除筛选</a>' if q or cursor else ""
        search = (
            f'<form class="search" action="{TENANTS}" method="get">'
            f'<input aria-label="搜索企业" placeholder="输入企业名称" name="q" value="{escape(q[:160], quote=True)}" maxlength="160">'
            f'<button type="submit">搜索</button>{reset}</form>'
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
            "企业管理",
            overview_bar + f'<div class="columns"><section aria-label="企业列表"><h2>企业列表</h2>{search}{table}{pagination}</section>'
            f'<section class="panel"><h2>{icon("plus")}开通企业</h2><p>创建企业空间后，系统将向首位管理员发送邀请邮件。</p>{create}</section></div>',
            active="tenants", description="管理平台上的企业空间、管理员邀请与服务状态。", email=actor.email,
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
            actor = account(request)
            tenant = tenants.detail(actor.id, tenant_id)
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
        if offer and tenant.status == "active" and offer.status in {"pending", "expired"}:
            invite += form(f"{TENANTS}/{tenant_id}/resend", csrf, field("key", "", "hidden", str(uuid4())), "重发邀请")
        upcoming = "suspended" if tenant.status == "active" else "active"
        label = "停用企业" if upcoming == "suspended" else "恢复企业"
        reason_input = field("reason", "停用原因") if upcoming == "suspended" else ""
        status = form(
            f"{TENANTS}/{tenant_id}/status", csrf, field("status", "", "hidden", upcoming) + reason_input, label
        )
        reason = f"<p>停用原因：{escape(tenant.suspension_reason)}</p>" if tenant.suspension_reason else ""
        response = shell(
            tenant.name,
            f'<p><a href="{TENANTS}">返回企业列表</a> · <a href="{AUDIT}?tenant_id={tenant.id}">查看企业审计</a></p>{info}'
            f'<section class="panel"><h2>首位管理员</h2>{invite}</section>'
            '<section class="panel"><h2>企业状态</h2>'
            f"<p>停用会暂停本企业的在线权限。成员的个人空间和其他企业可继续使用。</p>{reason}{status}</section>", active="tenants", email=actor.email,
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

    def resend_invitation(request: Request, tenant_id: UUID, body: dict[str, str]):
        try:
            key = str(UUID(body.get("key", "")))
        except ValueError:
            raise ApiError(422, "invalid_request", "Invalid form request") from None
        tenants.resend_admin(account(request), tenant_id, key, request.state.request_id)
        return RedirectResponse(f"{TENANTS}/{tenant_id}", status_code=303, headers=HEADERS)

    @router.post("/tenants/{tenant_id}/resend")
    async def resend(request: Request, tenant_id: UUID):
        try:
            return await run_in_threadpool(resend_invitation, request, tenant_id, await posted(request))
        except ApiError as exc:
            return problem(exc)

    @router.get("/users")
    def users(request: Request, q: str = "", cursor: UUID | None = None):
        try:
            actor = account(request)
            with auth.sessions() as db:
                data = list_users(db, actor.id, q.strip()[:320], cursor, 50)
        except ApiError as exc:
            return problem(exc)
        csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
        rows = []
        for user in data.items:
            action = "<span>运营账号</span>"
            if not user.operator:
                state = "disabled" if user.status == "active" else "active"
                button = "停用账号" if state == "disabled" else "恢复账号"
                reason = field("reason", "停用原因") if state == "disabled" else ""
                action = (
                    "<details><summary>更改状态</summary>"
                    + form(
                        f"{USERS}/{user.id}/status",
                        csrf,
                        field("status", "", "hidden", state) + reason,
                        button,
                    )
                    + "</details>"
                )
            label = "正常" if user.status == "active" else "已停用"
            tenant = escape(user.tenant_name) if user.tenant_name else "个人"
            rows.append(
                f"<tr><td>{escape(user.email)}<br><code>{user.id}</code></td>"
                f"<td>{tenant}</td><td>{badge(label, user.status)}</td><td>{action}</td></tr>"
            )
        if not rows:
            rows.append('<tr><td colspan="4">' + empty("users", "没有匹配的账号", "请检查邮箱后重试。") + "</td></tr>")
        response = shell(
            "账号管理",
            f'<form class="search" action="{USERS}"><label>搜索邮箱'
            f'<input name="q" value="{escape(q[:320], quote=True)}" maxlength="320"></label>'
            '<button type="submit">搜索</button></form>'
            '<div class="table-wrap"><table><thead><tr><th>账号</th><th>所属企业</th><th>状态</th><th>操作</th></tr>'
            f"</thead><tbody>{''.join(rows)}</tbody></table></div>{more(USERS, data.next_cursor, q=q)}", active="users", email=actor.email,
            description="停用账号会结束该账号的所有登录会话，保留企业成员关系和个人数据。",
        )
        browser_cookie(response, request, csrf)
        return response

    def update_user(request: Request, user_id: UUID, values: dict[str, str]):
        actor = account(request)
        with auth.sessions.begin() as db:
            change_user_status(db, actor.id, user_id, parsed(UserStatus, values), request.state.request_id)
        return RedirectResponse(USERS, status_code=303, headers=HEADERS)

    @router.post("/users/{user_id}/status")
    async def user_status(request: Request, user_id: UUID):
        try:
            return await run_in_threadpool(update_user, request, user_id, await posted(request))
        except ApiError as exc:
            return problem(exc)

    @router.get("/audit")
    def audit_log(request: Request, tenant_id: str = "", object_id: str = "", cursor: UUID | None = None):
        try:
            actor = account(request)
            tenant = UUID(tenant_id) if tenant_id else None
            target = UUID(object_id) if object_id else None
            with auth.sessions() as db:
                data = platform_audit(db, actor.id, tenant, target, cursor, 50)
        except ValueError:
            return shell(
                "请求未完成",
                '<p role="alert">请输入有效的企业编号或对象编号。</p><a href="/ops/audit">返回审计</a>',
                422,
            )
        except ApiError as exc:
            return problem(exc)
        filters = (
            f'<form class="search" action="{AUDIT}"><label>企业编号<input name="tenant_id" value="{tenant or ""}"></label>'
            f'<label>对象编号<input name="object_id" value="{target or ""}"></label><button type="submit">筛选</button></form>'
        )
        rows = "".join(
            f"<tr><td>{event.occurred_at:%Y-%m-%d %H:%M:%S}</td><td>{event.actor_id}</td>"
            f'<td data-action="{escape(event.action)}">{AUDIT_LABELS.get(event.action, "其他操作")}'
            f"<br>{escape(event.reason or '')}</td><td>{event.tenant_id or '平台'}</td>"
            f"<td>{event.object_id}</td><td>{escape(str(event.request_id))}</td></tr>"
            for event in data.items
        )
        if not rows:
            rows = '<tr><td colspan="6">' + empty("audit", "没有匹配的记录", "请检查企业编号和对象编号。") + "</td></tr>"
        return shell(
            "运营审计",
            '<a class="button" href="/ops/calls">查看模型调用 →</a>' + filters + '<div class="table-wrap"><table><thead><tr><th>时间（UTC）</th><th>操作人</th>'
            "<th>操作与原因</th><th>企业</th><th>对象</th><th>请求编号</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>{more(AUDIT, data.next_cursor, tenant_id=tenant_id, object_id=object_id)}", active="audit", email=actor.email,
            description="按企业或操作对象查看平台运营记录。",
        )

    return router
