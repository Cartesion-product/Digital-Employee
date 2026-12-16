"""Operator-only model call search and access-audited payload inspection."""

import json
from datetime import timedelta, timezone
from html import escape
from uuid import UUID

from fastapi import APIRouter, Request
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import undefer

from ..auth.browser import SESSION_COOKIE
from ..auth.service import AuthService
from ..errors import ApiError
from ..model_calls import ModelCall, decode_events
from ..models import PasswordIdentity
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


def display(value, fallback="未提供"):
    return escape(str(value)) if value is not None and value != "" else fallback


def tokens(call):
    usage = call.usage or {}
    return (usage.get("prompt_tokens", usage.get("input_tokens")),
            usage.get("completion_tokens", usage.get("output_tokens")), usage.get("total_tokens"))


def duration(value):
    return f"{value:,} 毫秒" if value is not None else "—"


def call_row(call, email, tenant, department):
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
        f'<td><a href="{ROOT}/{call.id}">查看详情 →</a></td></tr>'
    )


def records():
    return (select(ModelCall, PasswordIdentity.email, Tenant.name, Department.name)
            .join(TaskOwner, TaskOwner.id == ModelCall.task_id)
            .join(PasswordIdentity, PasswordIdentity.user_id == TaskOwner.user_id)
            .outerjoin(Tenant, Tenant.id == TaskOwner.tenant_id)
            .outerjoin(Department, Department.id == TaskOwner.department_id))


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


def detail(call, email, tenant, department):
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
        ("请求字节数", len(data)),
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
        f'<div class="row"><a href="{ROOT}">← 返回调用列表</a>{status}</div>{error}'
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
        + "</section>"
    )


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
                query = records()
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
            entries = f'<tr><td colspan="7">{hint}</td></tr>'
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
            '<th>结果</th><th>耗时</th><th>输入 / 输出 Token</th><th>审计</th></tr></thead>'
            f'<tbody>{entries}</tbody></table></div>'
            '<p class="quiet">用量按上游返回值展示，破折号表示未提供。耗时从发起请求算至读取结束或连接中断。</p>'
            + more(ROOT, next_id, model=model, q=q, state=state),
            active="calls", email=actor.email, description="按次查看模型调用结果、耗时、用量与请求原文。",
        )

    @router.get("/{call_id}")
    def inspect(request: Request, call_id: UUID):
        try:
            with auth.sessions.begin() as db:
                actor = operator(request, db)
                row = db.execute(records().options(undefer(ModelCall.request_body), undefer(ModelCall.response_body))
                                 .where(ModelCall.id == call_id)).one_or_none()
                if not row:
                    raise ApiError(404, "call_missing", "没有找到这次模型调用。")
                content = detail(*row)
                audit(db, None, actor.id, "operator", "model.call_viewed", call_id, request.state.request_id)
        except ApiError as exc:
            return problem(exc, target="calls")
        return shell("调用详情", content, active="calls", email=actor.email,
                     description="系统提示词与请求体以实际发送给上游的内容为准，原始响应保留流式事件顺序。")

    return router
