"""Account checkout and operator payment history."""

from html import escape
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..auth.browser import (
    BROWSER_COOKIE,
    HEADERS,
    SESSION_COOKIE,
    browser_cookie,
    field,
    form,
    posted,
)
from ..auth.service import AuthService
from ..credits import units_to_points
from ..errors import ApiError
from ..fulfillment import cancel_subscription
from ..membership_models import MembershipCreditCycle, MembershipSubscription
from ..models import PasswordIdentity
from ..order_models import PurchaseOrder
from ..orders import (
    Checkout,
    ProductView,
    beneficiary,
    catalog,
    checkout,
    history,
    owned_order,
    payment_configured,
    payment_simulation_enabled,
    simulate,
)
from .console import badge, empty, group, layout, nav_item, shell
from .context import read_context
from .management import require_operator
from .portal import problem

SHOP = "/account/orders"
OPS = "/ops/orders"
STATES = {
    "pending": ("待支付", "pending"),
    "paid": ("已支付", "active"),
    "cancelled": ("已取消", "inactive"),
}
GRANTS = {"none": "未发放", "pending": "待发放", "issued": "已发放", "review": "待核对"}
MEMBERSHIP_STATES = {"active": "有效", "cancelled": "已关闭续期", "expired": "已到期"}


def _path(tenant_id, order_id=None):
    suffix = f"/{order_id}" if order_id else ""
    return SHOP + suffix + (f"?tenant_id={tenant_id}" if tenant_id else "")


def _page(actor, title, content, description, status=200):
    links = group(
        "个人账号",
        nav_item("/account", "账号设置", "account")
        + nav_item("/account/credits", "积分与账本", "audit")
        + nav_item(SHOP, "购买与订单", "products", True),
    )
    return layout(
        title,
        content,
        links,
        root="/account",
        context="我的账号",
        area="账号中心",
        email=actor.email,
        description=description,
        status=status,
    )


def _error(exc):
    if exc.status == 401:
        return RedirectResponse(
            "/account/login?next=shop", status_code=303, headers=HEADERS
        )
    message = {
        "tenant_not_found": "当前账号无法访问此企业。",
        "tenant_permission_denied": "需要有效的企业购买权限。",
        "invalid_browser_request": "页面已过期，请重新打开订单。",
    }.get(exc.code, exc.message)
    return shell(
        "订单未完成",
        f'<p role="alert">{escape(message)}</p><a class="button" href="{SHOP}">返回个人订单</a>',
        exc.status,
    )


def _benefits(item: ProductView):
    gift = format(units_to_points(item.gift_units).normalize(), "f")
    if item.kind == "monthly_membership":
        return f"每月赠送 {gift} 积分 · {item.duration_days} 天"
    points = format(units_to_points(item.credit_units).normalize(), "f")
    bonus = f" ＋ 赠送 {gift}" if item.gift_units else ""
    return f"{points} 积分{bonus} · {item.duration_days} 天有效"


def _choices(context, tenant_id):
    choices = [(None, "个人空间")] + [
        (m.tenant_id, m.tenant_name)
        for m in context.memberships
        if "tenant.purchase" in m.permissions
    ]
    links = "".join(
        f'<a href="{_path(key)}" class="{"active" if key == tenant_id else ""}">{escape(label)}</a>'
        for key, label in choices
    )
    return f'<nav class="credit-spaces" aria-label="选择受益账户">{links}</nav>'


def _offer(product, tenant_id, csrf):
    item = ProductView.model_validate(product)
    fields = field("product_id", "", "hidden", str(item.id)) + field(
        "request_key", "", "hidden", str(uuid4())
    )
    action = (
        form(_path(tenant_id), csrf, fields, "确认订单")
        if payment_configured()
        else '<span class="quiet">测试支付未开启</span>'
    )
    kind = "月会员" if item.kind == "monthly_membership" else "积分包"
    return (
        '<article class="shop-offer">'
        f'<div><span class="quiet">{kind} · v{item.version}</span><h3>{escape(item.name)}</h3>'
        f'<p>{_benefits(item)}</p><p class="quiet">{escape(item.description)}</p></div>'
        f"<strong>{item.currency} {item.price_amount:,f}</strong>{action}</article>"
    )


def _history(rows, *, operator=False):
    body = ""
    for order, email in rows:
        detail = f"<code>{order.id}</code>"
        if not operator:
            detail = (
                f'<a class="button" href="{_path(order.tenant_id, order.id)}">查看订单</a>'
                + detail
            )
        else:
            detail = (
                f'<a href="/ops/reconciliation?q={order.id}">查看对账</a> · '
                f'<a href="/ops/refunds?order_id={order.id}">退款核对</a>'
                + detail
            )
        who = f"{escape(email)}<br>" if operator else ""
        item = ProductView.model_validate(order.snapshot)
        body += (
            f"<tr><td>{escape(item.name)} · v{item.version}<code>{order.created_at:%Y-%m-%d %H:%M} UTC</code></td>"
            f"<td>{who}{escape(order.beneficiary)}</td><td>{order.currency} {order.amount:f}</td>"
            f"<td>{badge(*STATES[order.payment_status])}{GRANTS[order.fulfillment_status]}</td>"
            f"<td>{detail}<code>测试流水 {order.payment_id}</code></td></tr>"
        )
    if not body:
        return empty(
            "products", "暂无订单", "创建订单后可在这里继续支付或查看发放状态。"
        )
    who = "购买人 / 受益账户" if operator else "受益账户"
    return (
        '<div class="table-wrap"><table class="purchase-history"><thead><tr><th>商品 / 时间</th>'
        f"<th>{who}</th><th>金额</th><th>支付 / 发放</th><th>订单与流水</th></tr></thead><tbody>{body}</tbody></table></div>"
    )


def _membership_panel(subscription, cycle, csrf, tenant_id):
    if subscription is None:
        return ""
    now = datetime.now(UTC)
    status = subscription.status
    if status in ("active", "cancelled") and subscription.current_period_end <= now:
        status = "expired"
    status_label = MEMBERSHIP_STATES.get(status, "待核对")
    gift_status = GRANTS.get(cycle.status, "待核对") if cycle else "待核对"
    gift_points = (
        format(units_to_points(cycle.gift_units).normalize(), "f") if cycle else "—"
    )
    period = cycle.period if cycle else subscription.current_period
    period_start = cycle.period_start if cycle else subscription.current_period_start
    period_end = cycle.period_end if cycle else subscription.current_period_end
    plan_name = subscription.snapshot.get("name", subscription.product_sku)
    action = ""
    if status == "active":
        path = f"/account/memberships/{subscription.id}/cancel"
        if tenant_id:
            path += f"?tenant_id={tenant_id}"
        action = form(path, csrf, "", "关闭会员续期")
    return (
        '<section class="membership-summary"><div class="row"><div><span class="quiet">会员状态</span>'
        f'<h2>{escape(plan_name)}</h2></div><strong>{status_label}</strong></div>'
        f'<p>第 {period} 期 · {period_start:%Y-%m-%d %H:%M} 至 '
        f'{period_end:%Y-%m-%d %H:%M} UTC</p>'
        f'<p>本期赠送 {gift_points} 积分 · {gift_status}</p>'
        f'{action}<p class="quiet">关闭续期不会缩短当前已付周期。</p></section>'
    )


def _detail(actor, order, csrf, db):
    item = ProductView.model_validate(order.snapshot)
    url = _path(order.tenant_id, order.id)
    actions = f'<a class="button" href="{url}">刷新状态</a>'
    membership_panel = ""
    if item.kind == "monthly_membership":
        cycle = db.scalar(
            select(MembershipCreditCycle).where(MembershipCreditCycle.order_id == order.id)
        )
        subscription = db.get(MembershipSubscription, cycle.subscription_id) if cycle else None
        if subscription:
            membership_panel = _membership_panel(subscription, cycle, csrf, order.tenant_id)
    if order.payment_status == "pending" and payment_simulation_enabled():
        for result, label in (("paid", "模拟支付成功"), ("cancelled", "取消支付")):
            post_url = (
                SHOP
                + f"/{order.id}/{result}"
                + (f"?tenant_id={order.tenant_id}" if order.tenant_id else "")
            )
            actions += form(post_url, csrf, "", label)
    content = (
        f'<a href="{_path(order.tenant_id)}">← 返回购买与订单</a>'
        f'<section><div class="row"><h2>{escape(item.name)} · v{item.version}</h2>{badge(*STATES[order.payment_status])}</div>'
        f'<p>{_benefits(item)}</p><p class="quiet">{escape(item.description)}</p>'
        f'{membership_panel}'
        f'<dl class="order-summary"><div><dt>支付金额</dt><dd>{order.currency} {order.amount:f}</dd></div>'
        f"<div><dt>受益账户</dt><dd>{escape(order.beneficiary)}</dd></div>"
        f"<div><dt>发放状态</dt><dd>{GRANTS[order.fulfillment_status]}</dd></div></dl>"
        f"<p>订单号　<code>{order.id}</code></p><p>测试渠道流水　<code>{order.payment_id}</code></p>"
        f'<div class="inline-actions">{actions}</div></section>'
    )
    return _page(
        actor,
        "订单详情",
        content,
        "测试渠道不会扣取真实款项。支付结果和权益发放进度分别显示。",
    )


def order_portal_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    def identity(request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    @router.get(SHOP)
    def shop(request: Request, tenant_id: UUID | None = None):
        try:
            actor = identity(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                account_id, name = beneficiary(db, actor, tenant_id)
                spaces = _choices(read_context(db, actor), tenant_id)
                subscription = db.scalar(
                    select(MembershipSubscription)
                    .where(MembershipSubscription.account_id == account_id)
                    .order_by(
                        MembershipSubscription.current_period_end.desc(),
                        MembershipSubscription.created_at.desc(),
                    )
                    .limit(1)
                )
                cycle = (
                    db.scalar(
                        select(MembershipCreditCycle).where(
                            MembershipCreditCycle.subscription_id == subscription.id,
                            MembershipCreditCycle.period == subscription.current_period,
                        )
                    )
                    if subscription
                    else None
                )
                offers = "".join(
                    _offer(p, tenant_id, csrf) for p in db.scalars(catalog(tenant_id))
                )
                orders = _history((o, "") for o in history(db, actor, account_id))
            offers = offers or empty(
                "products", "暂无在售商品", "当前账户还没有可购买的月会员或积分包。"
            )
            response = _page(
                actor,
                "购买与订单",
                spaces
                + _membership_panel(subscription, cycle, csrf, tenant_id)
                + f"<section><h2>可选商品</h2>{offers}</section><section><h2>最近订单</h2>{orders}</section>",
                f"受益账户为 {name}。此处仅供模拟支付，不会产生真实扣款。",
            )
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return _error(exc)

    @router.get(SHOP + "/{order_id}")
    def detail(request: Request, order_id: UUID, tenant_id: UUID | None = None):
        try:
            actor = identity(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                response = _detail(
                    actor, owned_order(db, actor, tenant_id, order_id), csrf, db
                )
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return _error(exc)

    def create(request, body):
        with auth.sessions.begin() as db:
            order = checkout(db, identity(request), body)
            return RedirectResponse(
                _path(body.tenant_id, order.id), status_code=303, headers=HEADERS
            )

    @router.post(SHOP)
    async def buy(request: Request, tenant_id: UUID | None = None):
        try:
            values = await posted(request)
            body = Checkout.model_validate({**values, "tenant_id": tenant_id})
            return await run_in_threadpool(create, request, body)
        except ValidationError:
            return _error(ApiError(422, "invalid_order", "请重新选择商品后下单。"))
        except ApiError as exc:
            return _error(exc)

    def settle(request, order_id, tenant_id, result):
        with auth.sessions.begin() as db:
            simulate(db, identity(request), tenant_id, order_id, result, request.state.request_id)
        return RedirectResponse(
            _path(tenant_id, order_id), status_code=303, headers=HEADERS
        )

    @router.post(SHOP + "/{order_id}/{result}")
    async def payment(
        request: Request,
        order_id: UUID,
        result: Literal["paid", "cancelled"],
        tenant_id: UUID | None = None,
    ):
        try:
            await posted(request)
            return await run_in_threadpool(settle, request, order_id, tenant_id, result)
        except ApiError as exc:
            return _error(exc)

    @router.post("/account/memberships/{subscription_id}/cancel")
    async def close_membership(request: Request, subscription_id: UUID, tenant_id: UUID | None = None):
        try:
            await posted(request)
            actor = identity(request)
            with auth.sessions.begin() as db:
                account_id, _ = beneficiary(db, actor, tenant_id, lock=True)
                cancel_subscription(db, actor, account_id, subscription_id)
            return RedirectResponse(
                _path(tenant_id), status_code=303, headers=HEADERS
            )
        except ApiError as exc:
            return _error(exc)

    @router.get(OPS)
    def operations(request: Request, order_id: UUID | None = None):
        try:
            actor = identity(request)
            with auth.sessions() as db:
                require_operator(db, actor.id)
                query = select(PurchaseOrder, PasswordIdentity.email).join(
                    PasswordIdentity, PasswordIdentity.user_id == PurchaseOrder.buyer_id
                )
                if order_id:
                    query = query.where(PurchaseOrder.id == order_id)
                rows = db.execute(
                    query.order_by(PurchaseOrder.created_at.desc()).limit(100)
                )
                content = _history(rows, operator=True)
            return shell(
                "支付订单",
                '<form class="search" method="get"><label>订单号<input name="order_id" required></label><button>查询</button>'
                f'<a href="{OPS}">全部订单</a></form>' + content,
                active="orders",
                email=actor.email,
                description="最近 100 笔测试订单，可按订单号核对受益账户、支付流水和发放进度。",
            )
        except ApiError as exc:
            return problem(exc, target="orders")

    return router
