"""Operator reconciliation. Sensitive model payloads stay behind the audited detail route."""

from html import escape
from secrets import token_urlsafe
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, form, posted
from ..auth.service import AuthService
from ..billing import actual_units
from ..errors import ApiError
from ..fulfillment import retry_fulfillment
from .call_portal import (
    BILLING, CHINA, STATES, display, duration, ledger_units, points,
    reconciliation_form, snapshot, tokens,
)
from .console import badge, empty, icon, shell
from .management import audit, require_operator
from .portal import problem
from .reconciliation import order_evidence, search

ROOT = "/ops/reconciliation"
GROUPS = {
    "orders": ("products", "订单发放", "核对收款、受益账户与权益流水。退款核对期间暂停发放。"),
    "calls": ("calls", "模型用量", "按调用时锁定的费率核算，实扣金额以积分账本为准。"),
    "failures": ("pause", "支付差异", "签名有效但订单、流水或金额不符的通知。差异记录不会改变订单。"),
    "replays": ("audit", "重复通知", "按支付事件统计首次接收之后的重复次数，重复通知不会触发新发放。"),
}
PAYMENT = {"pending": "待支付", "paid": "已支付", "cancelled": "已取消"}
FULFILLMENT = {"pending": "待发放", "issued": "已发放", "review": "发放待核对", "none": "未发放"}
GRANT = {"purchase_package": "积分包", "purchase_gift": "购包赠分", "membership_gift": "会员周期赠分"}
PAYMENT_ERRORS = {
    "payment_not_found": "找不到匹配的订单或支付流水",
    "payment_mismatch": "通知金额或币种与订单不符",
    "event_conflict": "通知编号与已有支付事件冲突",
}
ISSUES = {
    "database_integrity_error": "发放数据与数据库约束冲突",
    "temporary_database_error": "数据库暂不可用，等待自动重试",
    "unexpected_fulfillment_error": "发放服务异常",
    "membership_conflict": "已有其他会员权益",
    "payment_not_confirmed": "缺少有效付款记录",
    "refunded_before_fulfillment": "已在发放前退款",
}


def _time(value):
    return f'<time datetime="{value.isoformat()}">{value.astimezone(CHINA):%Y-%m-%d %H:%M:%S}</time>'


def _facts(fields):
    return '<div class="trace-facts">' + "".join(
        f'<div><span>{key}</span><code>{display(value, "—")}</code></div>'
        for key, value in fields if value is not None
    ) + "</div>"


def _trace(order_id):
    return f'<a href="{ROOT}?q={order_id}">追溯订单</a>'


def _audit(identifier):
    return f'<a href="/ops/audit?object_id={identifier}">操作审计</a>'


def _receipts(proof):
    items = ""
    for receipt, replay in proof.receipts:
        items += (
            f'<li><strong>{PAYMENT[receipt.result]}</strong> · {_time(receipt.received_at)}'
            f'<code>事件 {receipt.event_id}</code><code>首次请求 {display(receipt.request_id, "历史记录未采集")}</code>'
        )
        if replay:
            items += (f'<span>重复 {replay.repeats} 次 · {_time(replay.last_received_at)}</span>'
                      f'<code>最近请求 {escape(replay.request_id)}</code>')
        items += "</li>"
    return '<ul class="trace-lines">' + (items or "<li>尚无支付收据</li>") + "</ul>"


def _benefits(proof):
    items = ""
    if cycle := proof.cycle:
        status = "已赠分" if cycle.status == "issued" else "待周期开始时发放"
        items += (f'<li>会员第 {cycle.period} 期 · {status} · {points(cycle.gift_units)}'
                  f'<code>订阅 {cycle.subscription_id}</code>'
                  f'{_time(cycle.period_start)} 至 {_time(cycle.period_end)}</li>')
    for entry, undo in proof.grants:
        items += (f'<li>{GRANT[entry.source_type]} <strong>+{points(entry.amount_units)}</strong>'
                  f'<code>流水 {entry.id}</code><code>请求 {display(entry.request_id)}</code>')
        if undo:
            items += (f'<span>退款冲正 <strong>{points(undo.amount_units)}</strong></span>'
                      f'<code>流水 {undo.id}</code><code>请求 {display(undo.request_id)}</code>')
        items += "</li>"
    return '<ul class="trace-lines">' + (items or "<li>尚无入账流水</li>") + "</ul>"


def _retry(order, proof, csrf):
    if proof.refund or (order.fulfillment and order.fulfillment.last_error == "refunded_before_fulfillment"):
        label = "退款核对中，暂停发放" if proof.refund == "review" else "已确认退款，禁止再次发放"
        return f'<a href="/ops/refunds?order_id={order.id}">{label}</a>'
    if order.fulfillment_status != "review" or order.payment_status != "paid":
        return ""
    if not proof.paid:
        return '<p class="quiet">缺少有效付款收据，不能重试。</p>'
    if proof.grants or proof.cycle:
        return '<p class="quiet">已有发放记录，不能重复发放。</p>'
    item = order.snapshot
    benefit = (f'积分包 {points(item["credit_units"])} · 赠分 {points(item["gift_units"])}'
               if item["kind"] == "credit_pack" else
               f'会员 {item["duration_days"]} 天 · 周期赠分 {points(item["gift_units"])}')
    return (
        '<div class="trace-retry"><strong>重新发放前核对</strong>'
        f'<p>受益账户为 {escape(order.beneficiary)}，当前未入账。按原订单发放 {benefit}。'
        '重试将交回发放队列，操作人和说明会写入审计。</p>'
        + form(f"{ROOT}/orders/{order.id}/retry", csrf,
               '<label>核对说明<textarea name="reason" rows="2" maxlength="300" required '
               'placeholder="记录核对依据与已修复的问题"></textarea></label>', "确认后重试发放")
        + "</div>"
    )


def _order(order, email, proof, csrf, expanded):
    state = order.fulfillment_status
    error = order.fulfillment.last_error if order.fulfillment else None
    tone = {"issued": "active", "review": "failed"}.get(state, "pending")
    label = FULFILLMENT[state]
    if proof.refund:
        label, tone = ("已退款", "inactive") if proof.refund == "credits_reversed" else ("退款核对中", "pending")
    issue = (f'<p class="trace-issue">{ISSUES.get(error, "发放未完成")} '
             f'<code>待核对原因 {escape(error)}</code></p>') if error else ""
    return (
        f'<details class="trace-record"{" open" if expanded else ""}>'
        f'<summary>{badge(label, tone)}<b>{escape(str(order.snapshot["name"]))}</b>'
        f'<span>{escape(order.beneficiary)}</span><strong>{order.currency} {order.amount:f}</strong>'
        f'{_time(order.created_at)}</summary><div class="trace-body">{issue}'
        + _facts([("订单编号", order.id), ("支付流水", order.payment_id), ("收款状态", PAYMENT[order.payment_status]),
                  ("购买人", email), ("受益账户", order.account_id), ("下单请求", order.request_key)])
        + '<div class="trace-columns"><div><h3>支付收据</h3>' + _receipts(proof)
        + '</div><div><h3>权益与积分流水</h3>' + _benefits(proof) + "</div></div>"
        + _retry(order, proof, csrf)
        + f'<div class="inline-actions"><a href="/ops/orders?order_id={order.id}">订单详情</a>{_audit(order.id)}</div>'
        + "</div></details>"
    )


def _difference(call, reservation, charged):
    if not reservation:
        return "—"
    if call.billing_state == "released":
        return "已释放 " + points(reservation.reserved_units)
    if call.state == "running":
        return "请求进行中"
    if charged is not None:
        return "已释放 " + points(reservation.reserved_units - charged)
    if call.billing_state == "settled":
        return "缺少扣分流水"
    try:
        expected = actual_units(call.usage, snapshot(call))
    except ApiError:
        return "费率快照缺失"
    if expected is None:
        return "上游未返回完整用量"
    diff = reservation.reserved_units - expected
    return f'应扣 {points(expected)}，{"超出预占" if diff < 0 else "预计释放"} {points(abs(diff))}'


def _call(row, csrf, expanded):
    call, email, tenant, department, reservation, entry = row
    incoming, outgoing, _ = tokens(call)
    amount = ledger_units(entry, reservation)
    state = {"unknown": "用量待核对", "reserved": "调用中"}.get(call.billing_state, BILLING.get(call.billing_state, "未计费"))
    tone = {"unknown": "failed", "settled": "active"}.get(call.billing_state, "pending")
    usage_label = "人工核实" if (call.usage or {}).get("operator_reconciled") else "上游用量"
    facts = [
        ("平台请求", call.id), ("任务编号", call.task_id), ("上游请求", call.provider_request_id or "未提供"),
        ("模型", f"{call.provider} · {call.upstream_model}"), ("账号", email), ("部门", department),
        ("上游响应", call.response_id), ("预占编号", call.reservation_id),
        ("付款账户", reservation.account_id if reservation else None),
        ("扣分流水", entry.id if entry else "尚无扣分流水"), ("入账请求", entry.request_id if entry else None),
    ]
    error = f'<p class="trace-issue">{escape(call.error)}</p>' if call.error else ""
    if call.billing_state == "settled" and (
        not reservation or amount != call.charged_units or amount != reservation.settled_units
    ):
        state, tone = "账本差异", "failed"
        error += '<p class="trace-issue">调用摘要、预占与扣分流水不一致。请核查原记录，禁止再次扣分。</p>'
    return (
        f'<details class="trace-record"{" open" if expanded else ""}>'
        f'<summary>{badge(state, tone)}<b>{escape(call.code)}</b>'
        f'<span>{escape(tenant or "个人空间")} · {escape(email)}</span>'
        f'<strong>实扣 {points(amount)}</strong>{_time(call.started_at)}</summary>'
        f'<div class="trace-body"><p>{STATES[call.state]} · HTTP {call.http_status or "—"} · {duration(call.duration_ms)}</p>'
        f'{error}{_facts(facts)}<div class="trace-cost">'
        f'<div><span>{usage_label} · 输入 / 输出 Token</span>{display(incoming, "—")} / {display(outgoing, "—")}</div>'
        f'<div><span>锁定费率 v{call.rate_revision or "—"} · 每百万 Token</span>{points(call.input_rate_units)} / {points(call.output_rate_units)}</div>'
        f'<div><span>原预占</span>{points(reservation.reserved_units if reservation else None)}</div>'
        f'<div><span>结算差额</span>{_difference(call, reservation, amount)}</div></div>'
        + reconciliation_form(call, reservation, csrf)
        + f'<div class="inline-actions"><a href="/ops/calls/{call.id}">查看调用原文（留痕）</a>{_audit(call.id)}</div>'
        + "</div></details>"
    )


def _failure(row, order, expanded):
    expected = f"{PAYMENT[order.payment_status]} · {order.currency} {order.amount:f}" if order else "无匹配订单"
    return (
        f'<details class="trace-record"{" open" if expanded else ""}>'
        f'<summary>{badge("通知被拒", "failed")}<b>{PAYMENT_ERRORS[row.outcome_code]}</b>'
        f'<span>{PAYMENT[row.result]}</span><strong>{row.currency} {row.amount:f}</strong>'
        f'{_time(row.received_at)}</summary><div class="trace-body">'
        + _facts([("通知编号", row.event_id), ("请求编号", row.request_id), ("订单编号", row.order_id),
                  ("通知支付流水", row.payment_id), ("订单支付流水", order.payment_id if order else "—"),
                  ("订单状态与金额", expected)])
        + (_trace(order.id) if order else "")
        + "</div></details>"
    )


def _replay(replay, receipt, order, expanded):
    return (
        f'<details class="trace-record"{" open" if expanded else ""}>'
        f'<summary>{badge("已去重", "active")}<b>{escape(str(order.snapshot["name"]))}</b>'
        f'<span>{PAYMENT[receipt.result]}</span><strong>重复 {replay.repeats} 次</strong>'
        f'{_time(replay.last_received_at)}</summary><div class="trace-body">'
        + _facts([("支付事件", receipt.event_id), ("订单编号", order.id), ("支付流水", order.payment_id),
                  ("首次请求", receipt.request_id or "历史记录未采集"), ("最近请求", replay.request_id)])
        + f'<p>首次收到于 {_time(receipt.received_at)} · {_trace(order.id)}</p></div></details>'
    )


def _paging(key, page, pages, query, history):
    if page.pages == 1:
        return ""
    def link(number, label):
        params = {name: p.number for name, p in pages.items() if p.number > 1}
        params.update({key: number, "q": query, "history": int(history)})
        return f'<a href="{ROOT}?{escape(urlencode(params))}#{key}">{label}</a>'
    return (
        '<nav class="inline-actions" aria-label="分页">'
        + (link(page.number - 1, "上一页") if page.number > 1 else "")
        + f'<span>第 {page.number} / {page.pages} 页</span>'
        + (link(page.number + 1, "下一页") if page.number < page.pages else "")
        + "</nav>"
    )


def _content(db, csrf, query, history, numbers):
    pages = search(db, query, history, numbers)
    proofs = order_evidence(db, pages["orders"].rows)
    render = {
        "orders": lambda row, opened: _order(*row, proofs[row[0].id], csrf, opened),
        "calls": lambda row, opened: _call(row, csrf, opened),
        "failures": lambda row, opened: _failure(*row, opened),
        "replays": lambda row, opened: _replay(*row, opened),
    }
    reset = f'<a href="{ROOT}">清除</a>' if query or history else ""
    controls = (
        f'<form class="search trace-search" action="{ROOT}"><label>追溯关联记录'
        f'<input name="q" value="{escape(query)}" maxlength="256" placeholder="订单、支付事件、请求、任务、积分流水或账号"></label>'
        f'<button type="submit">查询</button>{reset}</form>'
        '<div class="row trace-filter">'
        + ('<strong>全部匹配记录</strong>' if query else
           f'<div class="inline-actions"><a href="{ROOT}"{" aria-current=true" if not history else ""}>待核对与通知</a>'
           f'<a href="{ROOT}?history=1"{" aria-current=true" if history else ""}>全部记录</a></div>')
        + '<span class="quiet">时间均为北京时间</span></div>'
    )
    shortcuts, sections = "", ""
    for key, page in pages.items():
        symbol, label, hint = GROUPS[key]
        tag = f'a href="#{key}"' if page.total else "div"
        shortcuts += (
            f'<{tag}><span>{icon(symbol)}{label}</span><strong>{page.total:,}</strong>'
            f'{"</a>" if page.total else "</div>"}'
        )
        if page.total:
            sections += (
                f'<section class="trace-group" id="{key}"><div class="row"><h2>{label}</h2>'
                + _paging(key, page, pages, query, history)
                + f'</div><p class="quiet">{hint}</p><div>'
                + "".join(render[key](row, bool(query) and page.total <= 3) for row in page.rows)
                + "</div></section>"
            )
    if not sections:
        sections = (empty("audit", "没有匹配的记录", "请检查编号或账号，再重新查询。") if query else
                    empty("active", "当前没有待核对记录" if not history else "暂无业务记录",
                          "可在全部记录中查看已完成的订单与模型调用，也可直接按编号查询。"))
    return controls + f'<nav class="trace-index" aria-label="对账分类">{shortcuts}</nav>' + sections


def reconciliation_routes(auth: AuthService):
    router = APIRouter(include_in_schema=False)

    @router.get(ROOT)
    def listing(request: Request, q: str = "", history: bool = False, orders: int = 1,
                calls: int = 1, failures: int = 1, replays: int = 1):
        try:
            actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            numbers = {"orders": orders, "calls": calls, "failures": failures, "replays": replays}
            with auth.sessions() as db:
                require_operator(db, actor.id)
                content = _content(db, csrf, q.strip()[:256], history, numbers)
            response = shell("运营对账", content, active="reconciliation", email=actor.email,
                             description="核对付款与发放记录，按模型用量追溯扣分。")
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return problem(exc, target="reconciliation")

    def retry_order(request, order_id: UUID, values: dict[str, str]):
        actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
        with auth.sessions.begin() as db:
            require_operator(db, actor.id)
            reason = values.get("reason", "").strip()
            if not reason or len(reason) > 300:
                raise ApiError(422, "review_reason_required", "请填写 1 至 300 字的核对说明。")
            retry_fulfillment(db, order_id)
            audit(db, None, actor.id, "operator", "order.fulfillment_retried",
                  order_id, request.state.request_id, reason=reason)
        return RedirectResponse(f"{ROOT}?q={order_id}", status_code=303, headers=HEADERS)

    @router.post(ROOT + "/orders/{order_id}/retry")
    async def retry(request: Request, order_id: UUID):
        try:
            return await run_in_threadpool(retry_order, request, order_id, await posted(request))
        except ApiError as exc:
            return problem(exc, target="reconciliation")

    return router
