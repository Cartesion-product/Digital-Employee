"""Operator-only model lifecycle and point schedule preview."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, posted
from ..auth.service import AuthService
from ..catalog import ModelChange, ModelRate, NewModel, PlatformModel, Rate, Rename, manage
from ..errors import ApiError
from .console import badge, icon, metrics, shell
from .management import require_operator
from .portal import problem

ROOT = "/ops/models"


def hidden(key, value):
    return field(key, "", "hidden", str(value))


def model_row(model, rates, csrf):
    path = f"{ROOT}/{model.id}"
    revision = hidden("revision", model.revision)
    label = escape(model.label)
    controls = ""
    if not model.is_default:
        action = "disable" if model.active else "enable"
        controls = form(path, csrf, revision + hidden("action", action), "下架" if model.active else "上架")
        if model.active:
            controls += form(path, csrf, revision + hidden("action", "default"), "设为默认")
    status = badge("默认模型", "pending") if model.is_default else (
        badge("已上架", "active") if model.active else badge("未上架", "inactive")
    )
    rename = form(f"{path}/rename", csrf, revision + field("label", "展示名称", value=model.label), "保存名称")
    current = rates[0] if rates else None
    inputs = "".join(
        f'<label>{title}积分<input type="number" name="{key}" min="0" step="0.0001" required '
        f'value="{getattr(current, key) if current else ""}"></label>'
        for key, title in (("input_points", "输入"), ("output_points", "输出"))
    )
    preview = form(f"{path}/preview", csrf, revision + inputs, "预览积分")
    history = "".join(
        f'<p>v{rate.revision} · {rate.created_at:%Y-%m-%d %H:%M} UTC<br>输入 {rate.input_points} · 输出 {rate.output_points}</p>'
        for rate in rates
    )
    return (
        f'<tr><td>{label}<code>{escape(model.code)}</code></td><td>{status}</td>'
        f'<td>{f"{current.input_points} / {current.output_points}" if current else "未配置"}'
        f'<details><summary>设置费率</summary>{preview}{history}</details></td>'
        f'<td><div class="inline-actions">{controls}</div>'
        f'<details><summary>编辑名称</summary>{rename}</details></td></tr>'
    )


def model_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix=ROOT, include_in_schema=False)

    def account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    def failure(exc):
        if exc.status in (401, 403):
            return problem(exc)
        return shell("模型管理", f'<p role="alert">{escape(exc.message)}</p><a href="{ROOT}">返回模型管理</a>',
                     exc.status, active="models")

    @router.get("")
    def listing(request: Request, q: str = ""):
        try:
            actor = account(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                require_operator(db, actor.id)
                models = db.scalars(select(PlatformModel).order_by(
                    PlatformModel.is_default.desc(), PlatformModel.active.desc(), PlatformModel.code
                )).all()
                history = {}
                for rate in db.scalars(select(ModelRate).order_by(ModelRate.revision.desc())):
                    history.setdefault(rate.model_id, []).append(rate)
                rows = "".join(model_row(m, history.get(m.id, []), csrf) for m in models
                               if q.strip().casefold() in (m.code + " " + m.label).casefold())
                active = sum(m.active for m in models)
        except ApiError as exc:
            return failure(exc)
        stats = metrics(("models", "全部模型", len(models)), ("active", "已上架", active),
                        ("pause", "未上架", len(models) - active))
        create = form(ROOT, csrf, field("code", "百炼模型标识") + field("label", "展示名称"), "添加模型")
        response = shell(
            "模型管理",
            stats + '<div class="columns"><section><div class="row"><h2>模型目录</h2>'
            f'<form class="search"><input name="q" aria-label="搜索模型" placeholder="搜索名称或标识" value="{escape(q)}">'
            '<button>搜索</button></form></div>'
            '<div class="table-wrap"><table><thead><tr><th>模型名称</th><th>供应状态</th>'
            '<th>输入 / 输出积分</th><th>管理</th></tr></thead>'
            f'<tbody>{rows or "<tr><td colspan=4>没有匹配的模型</td></tr>"}</tbody></table></div>'
            '<p class="quiet">费率单位为积分 / 百万 Token。当前只保存规则版本，暂不扣费。</p></section>'
            f'<section class="panel"><h2>{icon("plus")}添加模型</h2><p>供应方为阿里云百炼。请确认服务已开通对应模型。'
            f'新模型保存后处于未上架状态。</p>{create}</section></div>',
            active="models", email=actor.email,
            description="个人和企业空间共用上架目录。调整默认模型前，请确认新模型已可用。",
        )
        browser_cookie(response, request, csrf)
        return response

    def apply(request, model_id, values):
        actor = account(request)
        operation = request.url.path.rsplit("/", 1)[-1]
        schema = {"preview": Rate, "rates": Rate, "rename": Rename}.get(operation, ModelChange if model_id else NewModel)
        try:
            body = schema.model_validate(values)
        except ValidationError:
            raise ApiError(422, "invalid_model", "请检查标识、名称和非负费率。费率最多保留四位小数。") from None
        with auth.sessions.begin() as db:
            if operation == "preview":
                require_operator(db, actor.id)
                model = db.get(PlatformModel, model_id)
                if not model or model.revision != body.revision:
                    raise ApiError(409, "model_changed", "模型已变更，请刷新后重试。")
                estimate = (body.input_points * 10000 + body.output_points * 2000) / 1000000
                confirm = form(f"{ROOT}/{model_id}/rates", request.cookies[BROWSER_COOKIE],
                               "".join(hidden(k, v) for k, v in body.model_dump().items()), "保存费率版本")
                return shell("积分预览", f'<section><h2>{escape(model.label)}</h2>'
                             f'<p>每百万 Token 输入 {body.input_points}，输出 {body.output_points} 积分。</p>'
                             f'<p>输入 10,000 Token，输出 2,000 Token，预计 <strong>{estimate:f} 积分</strong>。</p>'
                             f'<p>保存后保留历史版本，暂不扣费。</p>{confirm}<a href="{ROOT}">取消</a></section>',
                             active="models", email=actor.email)
            manage(db, actor.id, request.state.request_id, model_id, body)
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post("")
    @router.post("/{model_id}")
    @router.post("/{model_id}/rename")
    @router.post("/{model_id}/preview")
    @router.post("/{model_id}/rates")
    async def save(request: Request, model_id: UUID | None = None):
        try:
            return await run_in_threadpool(apply, request, model_id, await posted(request))
        except ApiError as exc:
            return failure(exc)

    return router
