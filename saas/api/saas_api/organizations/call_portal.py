"""Operator-only model call search and access-audited payload inspection."""

import json
from datetime import timedelta, timezone
from html import escape
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import undefer
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, posted
from ..auth.service import AuthService
from ..billing import BillingPlan, actual_units
from ..credits import units_to_points
from ..credits_models import CreditLedgerEntry
from ..errors import ApiError
from ..model_calls import ModelCall, decode_events
from ..models import PasswordIdentity
from ..quota_models import CreditReservation
from ..quotas import release_reservation, settle_reservation
from ..task_models import TaskOwner
from ..vault import unseal
from .console import badge, empty, icon, metrics, shell
from .management import audit, require_operator
from .models import Department, Tenant
from .portal import more, problem

ROOT = "/ops/calls"
CHINA = timezone(timedelta(hours=8))
STATES = {"success": "成功", "failed": "失败", "interrupted": "中断", "running": "进行中"}
TONES = {"success": "active", "failed": "failed", "interrupted": "failed", "running": "pending"}
BILLING = {
    "settled": "已结算",
    "released": "已释放",
    "unknown": "待核对",
    "reserved": "已预占",
    "unbilled": "未计费",
    "free": "零费率",
    "test": "试运行",
    "denied": "额度拒绝",
    "not_sent": "未发送",
}


def display(value, fallback="未提供"):
    return escape(str(value)) if value is not None and value != "" else fallback


def tokens(call):
    usage = call.usage or {}
    return (usage.get("prompt_tokens", usage.get("input_tokens")),
            usage.get("completion_tokens", usage.get("output_tokens")), usage.get("total_tokens"))


def duration(value):
    return f"{value:,} 毫秒" if value is not None else "—"


def points(value):
    if value is None:
        return "—"
    return f"{units_to_points(value):,.4f}".rstrip("0").rstrip(".") + " 分"


def ledger_units(entry, reservation):
    if entry:
        return -entry.amount_units
    if reservation and (reservation.status == "released" or reservation.settled_units == 0):
        return 0
    return None


def call_row(call, email, tenant, department, reservation, entry):
    incoming, outgoing, total = tokens(call)
    return (
        f'<tr><td><a href="{ROOT}/{call.id}">{call.started_at.astimezone(CHINA):%m-%d %H:%M:%S}</a>'
        f'<code>{call.id.hex[:12]}</code></td>'
        f'<td>{escape(call.code)}{" · 试运行" if call.is_test else ""}<code>{escape(call.provider)}</code></td>'
        f'<td>{escape(email)}<code>{display(tenant, "个人空间")} {display(department, "")}</code></td>'
        f'<td>{badge(STATES[call.state], TONES[call.state])}<code>{display(call.http_status, "—")} · '
        f'{"流式" if call.streaming else "普通"}</code></td>'
        f'<td>{duration(call.duration_ms)}<code>首字节 {duration(call.first_byte_ms)}</code></td>'
        f'<td>{display(incoming, "—")} / {display(outgoing, "—")}<code>总计 {display(total, "—")}</code></td>'
        f'<td>{escape(BILLING.get(call.billing_state, call.billing_state))}<code>实扣 {points(ledger_units(entry, reservation))}</code></td>'
        f'<td><a href="{ROOT}/{call.id}">查看详情 →</a><br><a href="/ops/reconciliation?q={call.id}">查看对账</a></td></tr>'
    )


def records():
    return (select(ModelCall, PasswordIdentity.email, Tenant.name, Department.name)
            .join(TaskOwner, TaskOwner.id == ModelCall.task_id)
            .join(PasswordIdentity, PasswordIdentity.user_id == TaskOwner.user_id)
            .outerjoin(Tenant, Tenant.id == TaskOwner.tenant_id)
            .outerjoin(Department, Department.id == TaskOwner.department_id))


def with_billing():
    return records().add_columns(CreditReservation, CreditLedgerEntry).outerjoin(
        CreditReservation, CreditReservation.id == ModelCall.reservation_id
    ).outerjoin(CreditLedgerEntry, CreditLedgerEntry.reservation_id == CreditReservation.id)


def transcript(raw, stream):
    output = []
    try:
        for event in decode_events(raw, stream):
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                continue
            choices = event.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                continue
            message = choices[0].get("delta" if stream else "message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                output.append(message["content"])
    except (ValueError, RecursionError):
        pass
    return "".join(output).encode("utf-8", "replace").decode()


def panel(title, value, *, expanded=False):
    return (f'<details class="call-body"{" open" if expanded else ""}>'
            f'<summary>{title}</summary><pre>{escape(value)}</pre></details>')


def can_release(call):
    return (call.state == "failed" and call.http_status is None and not call.provider_request_id
            and not call.response_bytes and not call.response_id and not call.usage)


def snapshot(call):
    if None in (call.rate_id, call.rate_revision, call.input_rate_units, call.output_rate_units):
        raise ApiError(409, "rate_snapshot_missing", "该调用没有可用于结算的费率快照。")
    return BillingPlan(call.rate_id, call.rate_revision, call.input_rate_units, call.output_rate_units,
                       call.estimated_units or 0)


def reconciliation_form(call, reservation, csrf):
    if reservation is None or call.billing_state not in ("reserved", "unknown"):
        return ""
    if call.state == "running" or call.finished_at is None:
        return '<p class="quiet">请求进行中，暂不可处理。</p>'
    if reservation.status not in ("reserved", "unknown"):
        return '<p class="quiet">预占已解除，请核对历史账本。</p>'
    action = f"{ROOT}/{call.id}"
    token_fields = (
        '<label>上游确认输入 Token<input type="number" name="input_tokens" min="0" max="10000000" required></label>'
        '<label>上游确认输出 Token<input type="number" name="output_tokens" min="0" max="10000000" required></label>'
    )
    reconcile_form = form(f"{action}/preview", csrf, token_fields, "预览结算差额")
    release_fields = ('<label class="option"><input type="checkbox" name="confirmed_not_sent" value="yes" required>'
                      f'确认请求从未发送到上游，实扣 0 分，释放 {points(reservation.reserved_units)}</label>')
    release_form = form(f"{action}/release", csrf, release_fields, "释放预占") if can_release(call) else ""
    return (
        '<section class="call-reconciliation"><h2>待核对的积分预占</h2>'
        '<p class="quiet">按服务商账单填写实际用量。超过预占的部分不会自动补扣。</p>'
        + reconcile_form + release_form + "</section>"
    )


def detail(call, email, tenant, department, reservation, entry, csrf):
    data = unseal(f"request:{call.id}", call.request_body)
    try:
        messages = json.loads(data).get("messages", [])
    except (ValueError, RecursionError):
        messages = []
    prompts = [m for m in messages if isinstance(m, dict) and m.get("role") in ("system", "developer")]
    raw = unseal(f"response:{call.id}", call.response_body) if call.response_body else b""
    text = transcript(raw, call.streaming) if call.http_status == 200 else ""
    incoming, outgoing, total = tokens(call)
    usage = call.usage or {}
    facts = [
        ("平台请求编号", call.id.hex), ("上游请求编号", call.provider_request_id), ("任务编号", call.task_id),
        ("账号", email), ("工作空间", tenant or "个人空间"), ("部门", department or "—"),
        ("服务商", call.provider), ("平台标识与版本", f"{call.code} · v{call.revision}"), ("上游模型名", call.upstream_model),
        ("请求时间（北京时间）", f"{call.started_at.astimezone(CHINA):%Y-%m-%d %H:%M:%S}"),
        ("完成时间（北京时间）", f"{call.finished_at.astimezone(CHINA):%Y-%m-%d %H:%M:%S}" if call.finished_at else "—"),
        ("返回方式", "流式" if call.streaming else "普通"),
        ("调用来源", "运营试运行" if call.is_test else "工作空间任务"),
        ("上游响应编号", call.response_id), ("实际返回模型", call.response_model),
        ("上游 HTTP 状态", call.http_status), ("结束原因", call.finish_reason), ("响应字节数", call.response_bytes),
        ("输入 Token", incoming), ("输出 Token", outgoing), ("总 Token", total),
        ("命中缓存 Token", usage.get("cached_tokens")), ("推理 Token", usage.get("reasoning_tokens")),
        ("请求字节数", len(data)), ("计费状态", BILLING.get(call.billing_state, call.billing_state)),
        ("扣费积分", points(ledger_units(entry, reservation))), ("预占积分", points(reservation.reserved_units if reservation else None)),
        ("锁定费率版本", call.rate_revision), ("扣分流水", entry.id if entry else None),
        ("输入费率（每百万 Token）", points(call.input_rate_units)),
        ("输出费率（每百万 Token）", points(call.output_rate_units)),
    ]
    metadata = "".join(f"<div><dt>{label}</dt><dd>{display(value)}</dd></div>" for label, value in facts)
    status = badge(STATES[call.state], TONES[call.state])
    error = f'<p role="alert">{escape(call.error)}</p>' if call.error else ""
    prompt_text = "\n\n".join(
        f"[{msg['role']}]\n" + (msg["content"] if isinstance(msg.get("content"), str)
                                else json.dumps(msg.get("content"), indent=2, ensure_ascii=False))
        for msg in prompts
    ) or "本次请求没有系统或开发者消息。"
    response_label = "原始响应 · 事件流" if call.streaming and call.http_status == 200 else "原始响应"
    return (
        f'<div class="row"><a href="{ROOT}">← 返回调用列表</a><a href="/ops/reconciliation?q={call.id}">查看对账</a>{status}</div>{error}'
        f'<div class="access-count"><span>总耗时 <strong>{duration(call.duration_ms)}</strong></span>'
        f'<span>首字节 <strong>{duration(call.first_byte_ms)}</strong></span></div>'
        f'<dl class="call-meta">{metadata}</dl>'
        '<section><h2>请求与响应</h2><p class="quiet">以下内容可能包含用户数据。查看操作已记录，请按授权范围使用。</p>'
        + panel("系统提示词", prompt_text, expanded=True)
        + panel("对话消息", json.dumps([m for m in messages if not isinstance(m, dict)
                                      or m.get("role") not in ("system", "developer")], indent=2, ensure_ascii=False))
        + panel("完整请求 · JSON", data.decode(errors="replace"), expanded=True)
        + (panel("回复正文", text, expanded=True) if text else "")
        + panel(response_label, raw.decode(errors="replace") or "尚未收到响应正文。", expanded=True)
        + reconciliation_form(call, reservation, csrf)
        + "</section>"
    )


def _charge(call, values):
    try:
        incoming = int(values.get("input_tokens", ""))
        outgoing = int(values.get("output_tokens", ""))
    except ValueError:
        raise ApiError(422, "invalid_usage", "请输入非负整数 Token 用量。") from None
    if min(incoming, outgoing) < 0 or max(incoming, outgoing) > 10_000_000:
        raise ApiError(422, "invalid_usage", "Token 用量必须在 0 到 10,000,000 之间。")
    charged = actual_units({"prompt_tokens": incoming, "completion_tokens": outgoing}, snapshot(call))
    return incoming, outgoing, charged


def _check_pending(call, reservation):
    if call.state == "running" or call.finished_at is None:
        raise ApiError(409, "call_in_progress", "请求仍在进行中。")
    if reservation is None:
        raise ApiError(503, "reservation_unavailable", "积分预占记录不可用。")
    if call.billing_state not in ("reserved", "unknown") or reservation.status not in ("reserved", "unknown"):
        raise ApiError(409, "call_already_resolved", "这次模型调用已完成计费核对。")


def _preview(actor, row, values, csrf):
    call, email, tenant, department, reservation, _ = row
    _check_pending(call, reservation)
    incoming, outgoing, charged = _charge(call, values)
    difference = reservation.reserved_units - charged
    group = f' · {escape(department)}' if department else ""
    content = (
        f'<section class="trace-confirm"><h2>{escape(call.code)} · {escape(tenant or "个人空间")}</h2>'
        f'<p>{escape(email)}{group} · 付款账户 <code>{reservation.account_id}</code></p>'
        f'<p>调用 <code>{call.id}</code> · 上游请求 <code>{display(call.provider_request_id)}</code></p>'
        f'<p>锁定费率 v{call.rate_revision} · 每百万 Token 输入 {points(call.input_rate_units)}，'
        f'输出 {points(call.output_rate_units)}。核实用量为输入 {incoming:,}、输出 {outgoing:,} Token。</p>'
        f'<dl class="metrics"><div><dt>原预占</dt><dd>{points(reservation.reserved_units)}</dd></div>'
        f'<div><dt>应扣</dt><dd>{points(charged)}</dd></div>'
        f'<div><dt>{"超出预占" if difference < 0 else "结算后释放"}</dt><dd>{points(abs(difference))}</dd></div></dl>'
        '<div class="inline-actions">'
    )
    if difference < 0:
        content += '<p role="alert">实际用量超过预占额度，当前没有补扣。保留预占，等待再次核对。</p>'
    else:
        fields = (field("input_tokens", "", "hidden", str(incoming))
                  + field("output_tokens", "", "hidden", str(outgoing))
                  + field("confirmed_units", "", "hidden", str(charged)))
        content += form(f"{ROOT}/{call.id}/reconcile", csrf, fields, "确认按原费率结算")
    content += f'<a href="/ops/reconciliation?q={call.id}#calls">返回核对</a></div></section>'
    return shell("确认结算差额", content, active="reconciliation", email=actor.email,
                 description="请对照服务商账单。确认后仅结算本次预占，不会重新调用模型。",
                 status=409 if difference < 0 else 200)


def call_routes(auth: AuthService):
    router = APIRouter(prefix=ROOT, include_in_schema=False)

    def operator(request, db):
        actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
        require_operator(db, actor.id)
        return actor

    @router.get("")
    def listing(request: Request, model: str = "", q: str = "", state: str = "", cursor: UUID | None = None):
        try:
            with auth.sessions() as db:
                actor = operator(request, db)
                query = with_billing()
                model, q = model.strip()[:100], q.strip()[:256]
                if state in STATES:
                    query = query.where(ModelCall.state == state)
                if model:
                    query = query.where(ModelCall.code == model)
                if q:
                    filters = [item.icontains(q, autoescape=True) for item in
                               (PasswordIdentity.email, Tenant.name, ModelCall.provider, ModelCall.upstream_model,
                                ModelCall.provider_request_id, ModelCall.response_id)]
                    try:
                        identity = UUID(q)
                        filters.extend([ModelCall.id == identity, ModelCall.task_id == identity,
                                        TaskOwner.tenant_id == identity, TaskOwner.user_id == identity])
                    except ValueError:
                        pass
                    query = query.where(or_(*filters))
                total, good, failed = db.execute(query.with_only_columns(
                    func.count(ModelCall.id), func.count().filter(ModelCall.state == "success"),
                    func.count().filter(ModelCall.state.in_(("failed", "interrupted"))),
                )).one()
                if cursor:
                    boundary = db.get(ModelCall, cursor)
                    if boundary:
                        query = query.where(tuple_(ModelCall.started_at, ModelCall.id) < (boundary.started_at, cursor))
                rows = db.execute(query.order_by(ModelCall.started_at.desc(), ModelCall.id.desc()).limit(31)).all()
                entries = "".join(call_row(*row) for row in rows[:30])
                next_id = rows[29][0].id if len(rows) > 30 else None
        except ApiError as exc:
            return problem(exc, target="calls")
        if not entries:
            hint = empty("calls", "暂无调用记录", "模型发起请求后，可在此查看耗时、用量和原始内容。")
            entries = f'<tr><td colspan="8">{hint}</td></tr>'
        options = "".join(f'<option value="{key}"{" selected" if key == state else ""}>{label}</option>'
                          for key, label in STATES.items())
        return shell(
            "模型调用",
            metrics(("calls", "调用总数", total), ("active", "成功", good), ("pause", "失败或中断", failed))
            + f'<form class="search" action="{ROOT}">'
            f'<label>平台模型<input name="model" placeholder="平台标识" value="{escape(model)}"></label>'
            f'<label>搜索调用<input name="q" placeholder="账号、企业、服务商或编号" value="{escape(q)}"></label>'
            f'<label>调用结果<select name="state"><option value="">全部</option>{options}</select></label>'
            f'<button type="submit">筛选</button><a href="{ROOT}">清除</a></form>'
            '<div class="table-wrap"><table><thead><tr><th>时间（北京）</th><th>模型</th><th>账号 / 空间</th>'
            '<th>结果</th><th>耗时</th><th>输入 / 输出 Token</th><th>计费</th><th>审计</th></tr></thead>'
            f'<tbody>{entries}</tbody></table></div>'
            '<p class="quiet">用量按上游返回值展示，破折号表示未提供。耗时从发起请求算至读取结束或连接中断。</p>'
            + more(ROOT, next_id, model=model, q=q, state=state),
            active="calls", email=actor.email, description="按次查看模型调用结果、耗时、用量与请求原文。",
        )

    @router.get("/{call_id}")
    def inspect(request: Request, call_id: UUID):
        try:
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions.begin() as db:
                actor = operator(request, db)
                row = db.execute(with_billing().options(undefer(ModelCall.request_body), undefer(ModelCall.response_body))
                                 .where(ModelCall.id == call_id)).one_or_none()
                if not row:
                    raise ApiError(404, "call_missing", "没有找到这次模型调用。")
                content = detail(*row, csrf)
                audit(db, None, actor.id, "operator", "model.call_viewed", call_id, request.state.request_id)
        except ApiError as exc:
            return problem(exc, target="calls")
        response = shell("调用详情", content, active="calls", email=actor.email,
                         description="系统提示词与请求体以实际发送给上游的内容为准，原始响应保留流式事件顺序。")
        browser_cookie(response, request, csrf)
        return response

    def preview(request, call_id, values):
        with auth.sessions() as db:
            actor = operator(request, db)
            row = db.execute(with_billing().where(ModelCall.id == call_id)).one_or_none()
            if row is None:
                raise ApiError(404, "call_missing", "没有找到待核对的模型调用。")
            return _preview(actor, row, values, request.cookies[BROWSER_COOKIE])

    @router.post("/{call_id}/preview")
    async def preview_usage(request: Request, call_id: UUID):
        try:
            return await run_in_threadpool(preview, request, call_id, await posted(request))
        except ApiError as exc:
            return problem(exc, target="calls")

    def resolve_call(request, call_id, values, *, release=False):
        actor = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
        with auth.sessions.begin() as db:
            require_operator(db, actor.id)
            call = db.scalar(select(ModelCall).where(ModelCall.id == call_id).with_for_update())
            if call is None or call.reservation_id is None:
                raise ApiError(404, "call_missing", "没有找到待核对的模型调用。")
            reservation = db.get(CreditReservation, call.reservation_id)
            _check_pending(call, reservation)
            if release:
                if values.get("confirmed_not_sent") != "yes" or not can_release(call):
                    raise ApiError(422, "release_confirmation_required", "请确认请求从未发送到上游。")
                release_reservation(db, reservation.id, confirmed_not_sent=True)
                call.billing_state = "released"
                call.charged_units = 0
                audit(db, None, actor.id, "operator", "model.call_reservation_released", call.id,
                      request.state.request_id, reason=f"确认未发送，释放 {points(reservation.reserved_units)}")
            else:
                input_tokens, output_tokens, charged = _charge(call, values)
                if charged > reservation.reserved_units:
                    raise ApiError(409, "reservation_overage", "实际用量超过预占额度，当前不会自动补扣。")
                if values.get("confirmed_units") != str(charged):
                    raise ApiError(409, "preview_required", "请预览并确认结算差额。")
                settle_reservation(db, reservation.id, charged, actor_id=actor.id,
                                   request_id=request.state.request_id)
                call.usage = {
                    **(call.usage or {}),
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                    "operator_reconciled": True,
                }
                call.charged_units = charged
                call.billing_state = "settled"
                audit(db, None, actor.id, "operator", "model.call_usage_reconciled", call.id,
                      request.state.request_id,
                      reason=f"输入 {input_tokens}，输出 {output_tokens} Token，费率 v{call.rate_revision}，实扣 {points(charged)}")

    @router.post("/{call_id}/reconcile")
    async def reconcile_usage(request: Request, call_id: UUID):
        try:
            values = await posted(request)
            await run_in_threadpool(resolve_call, request, call_id, values)
        except ApiError as exc:
            return problem(exc, target="calls")
        return RedirectResponse(f"/ops/reconciliation?q={call_id}#calls", status_code=303, headers=HEADERS)

    @router.post("/{call_id}/release")
    async def release_usage(request: Request, call_id: UUID):
        try:
            values = await posted(request)
            await run_in_threadpool(resolve_call, request, call_id, values, release=True)
        except ApiError as exc:
            return problem(exc, target="calls")
        return RedirectResponse(f"/ops/reconciliation?q={call_id}#calls", status_code=303, headers=HEADERS)

    return router
