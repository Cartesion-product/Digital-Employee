"""Operator-only model lifecycle and point schedule preview."""

from html import escape
from secrets import token_urlsafe
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from ..auth.browser import BROWSER_COOKIE, HEADERS, SESSION_COOKIE, browser_cookie, field, form, posted
from ..auth.service import AuthService
from ..catalog import BEIJING, ModelChange, ModelRate, PlatformModel, Rate, Rename, manage
from ..errors import ApiError
from ..inference import forward, prepare
from ..tasks import PersonalSpace, StartTask, start_task
from .console import badge, icon, metrics, shell
from .management import require_operator
from .model_editor import ROOT, configuration, editor
from .portal import problem


def hidden(key, value):
    return field(key, "", "hidden", str(value))


def model_row(model, rates, csrf, now):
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
    edit = f'<a class="button" href="{path}/edit">编辑配置</a>'
    trial = form(f"{path}/test", csrf, revision, "确认试运行")
    current = next((rate for rate in rates if rate.effective_at <= now), None)
    inputs = "".join(
        f'<label>{title}积分<input type="number" name="{key}" min="0" step="0.0001" required '
        f'value="{getattr(current, key) if current else ""}"></label>'
        for key, title in (("input_points", "输入"), ("output_points", "输出"))
    )
    inputs += ('<label>生效时间（北京时间）<input type="datetime-local" name="effective_at">'
               '<small>留空立即生效。已排期版本仍会按时生效。</small></label>')
    preview = form(f"{path}/preview", csrf, revision + inputs, "预览积分")
    history = "".join(
        f'<p>v{rate.revision} · {"当前生效" if rate is current else "待生效" if rate.effective_at > now else "历史版本"}'
        f'<br>{rate.effective_at.astimezone(BEIJING):%Y-%m-%d %H:%M:%S} 北京时间'
        f'<br>输入 {rate.input_points} · 输出 {rate.output_points}</p>'
        for rate in rates
    )
    scheduled = [rate for rate in rates if rate.effective_at > now]
    upcoming = f'<code>下次生效 {scheduled[-1].effective_at.astimezone(BEIJING):%m-%d %H:%M} 北京时间</code>' if scheduled else ""
    return (
        f'<tr><td>{label}<code>{escape(model.code)}</code></td>'
        f'<td>{escape(model.provider)}<code>{escape(model.upstream_model)}</code></td><td>{status}</td>'
        f'<td>{f"{current.input_points} / {current.output_points}" if current else "未配置"}'
        f'{upcoming}<details><summary>设置费率</summary>{preview}{history}</details></td>'
        f'<td><div class="inline-actions">{edit}{controls}</div>'
        f'<div class="inline-actions"><details><summary>试运行</summary>'
        f'<p>使用已保存的配置发送一次简短请求，可能产生上游费用。</p>{trial}</details>'
        f'<a href="/ops/calls?model={model.code}">查看调用 →</a></div></td></tr>'
    )


def model_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix=ROOT, include_in_schema=False)

    def account(request: Request):
        return auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")

    def failure(exc, *, target="models"):
        if exc.status in (401, 403):
            return problem(exc, target=target)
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
                now = db.scalar(select(func.now()))
                for rate in db.scalars(select(ModelRate).order_by(ModelRate.effective_at.desc(), ModelRate.revision.desc())):
                    history.setdefault(rate.model_id, []).append(rate)
                rows = "".join(model_row(m, history.get(m.id, []), csrf, now) for m in models
                               if q.strip().casefold() in " ".join((m.code, m.label, m.provider, m.upstream_model)).casefold())
                active = sum(m.active for m in models)
        except ApiError as exc:
            return failure(exc)
        stats = metrics(("models", "全部模型", len(models)), ("active", "已上架", active),
                        ("pause", "未上架", len(models) - active))
        response = shell(
            "模型管理",
            stats + '<section><div class="row"><h2>模型目录</h2>'
            f'<form class="search"><input name="q" aria-label="搜索模型" placeholder="名称、服务商或标识" value="{escape(q)}">'
            f'<button>搜索</button></form><a class="button primary" href="{ROOT}/new">{icon("plus")}添加模型</a></div>'
            '<div class="table-wrap"><table><thead><tr><th>模型名称 / 平台标识</th><th>服务商 / 上游模型</th><th>供应状态</th>'
            '<th>输入 / 输出积分</th><th>管理</th></tr></thead>'
            f'<tbody>{rows or "<tr><td colspan=5>没有匹配的模型</td></tr>"}</tbody></table></div>'
            '<p class="quiet">按每百万 Token 设置积分。新请求使用当时生效的费率，在途请求按原版本结算。</p></section>',
            active="models", email=actor.email,
            description="管理模型接入、推理参数和积分费率。企业可在上架范围内分配使用权限。",
        )
        browser_cookie(response, request, csrf)
        return response

    @router.get("/new")
    @router.get("/{model_id}/edit")
    def edit(request: Request, model_id: UUID | None = None):
        try:
            actor = account(request)
            csrf = request.cookies.get(BROWSER_COOKIE) or token_urlsafe(32)
            with auth.sessions() as db:
                require_operator(db, actor.id)
                model = db.get(PlatformModel, model_id) if model_id else None
                if model_id and not model:
                    raise ApiError(404, "model_not_found", "模型不存在。")
                response = editor(actor, csrf, model)
            browser_cookie(response, request, csrf)
            return response
        except ApiError as exc:
            return failure(exc, target="models" if model_id else "new_model")

    def configure(request, model_id, values):
        actor = account(request)
        try:
            with auth.sessions.begin() as db:
                require_operator(db, actor.id)
                body = configuration(values, model_id is not None)
                manage(db, actor.id, request.state.request_id, model_id, body)
        except ApiError as exc:
            if exc.status != 422 and exc.code != "duplicate_model":
                raise
            with auth.sessions() as db:
                require_operator(db, actor.id)
                model = db.get(PlatformModel, model_id) if model_id else None
                if model_id and (not model or str(model.revision) != values.get("revision")):
                    raise ApiError(409, "model_changed", "模型已变更，请刷新后重试。") from None
                return editor(actor, request.cookies[BROWSER_COOKIE], model, values=values, error=exc)
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post("")
    @router.post("/{model_id}/configuration")
    async def save_configuration(request: Request, model_id: UUID | None = None):
        try:
            return await run_in_threadpool(configure, request, model_id, await posted(request, limit=24))
        except ApiError as exc:
            return failure(exc)

    def trial(request, model_id, values):
        actor = account(request)
        with auth.sessions.begin() as db:
            require_operator(db, actor.id)
            model = db.get(PlatformModel, model_id)
            if not model or str(model.revision) != values.get("revision"):
                raise ApiError(409, "model_changed", "模型已变更，请刷新后重试。")
            task = start_task(db, actor, StartTask(request_id=uuid4(), space=PersonalSpace(kind="personal")))
            db.expunge(model)
        body = {"messages": [{"role": "user", "content": "连接测试，请只回复 OK。"}], "max_tokens": 16}
        ref = request.state.request_id
        try:
            forward(auth.sessions, ref, task.task_id, model, prepare(body, model), False, is_test=True)
        except ApiError as exc:
            if exc.code not in ("models_disabled", "model_unavailable"):
                raise
        return RedirectResponse(f"/ops/calls/{ref}", status_code=303, headers=HEADERS)

    @router.post("/{model_id}/test")
    async def test_saved_model(request: Request, model_id: UUID):
        try:
            return await run_in_threadpool(trial, request, model_id, await posted(request))
        except ApiError as exc:
            return failure(exc)

    def apply(request, model_id, values):
        actor = account(request)
        operation = request.url.path.rsplit("/", 1)[-1]
        schema = {"preview": Rate, "rates": Rate, "rename": Rename}.get(operation, ModelChange)
        try:
            body = schema.model_validate(values)
        except ValidationError:
            raise ApiError(422, "invalid_model", "请检查模型信息、非负费率和生效时间。费率最多保留四位小数。") from None
        with auth.sessions.begin() as db:
            if operation == "preview":
                require_operator(db, actor.id)
                model = db.get(PlatformModel, model_id)
                if not model or model.revision != body.revision:
                    raise ApiError(409, "model_changed", "模型已变更，请刷新后重试。")
                estimate = (body.input_points * 10000 + body.output_points * 2000) / 1000000
                activation = body.activation_label(db)
                fields = body.model_dump(exclude={"effective_at"})
                if body.effective_at:
                    fields["effective_at"] = body.effective_at.strftime("%Y-%m-%dT%H:%M")
                confirm = form(f"{ROOT}/{model_id}/rates", request.cookies[BROWSER_COOKIE],
                               "".join(hidden(k, v) for k, v in fields.items()), "保存费率版本")
                return shell("积分预览", f'<section><h2>{escape(model.label)}</h2>'
                             f'<p>每百万 Token 输入 {body.input_points}，输出 {body.output_points} 积分。</p>'
                             f'<p>输入 10,000 Token，输出 2,000 Token，预计 <strong>{estimate:f} 积分</strong>。</p>'
                             f'<p>{activation}。只影响生效后的新请求。同一时间以最新版本为准。</p>'
                             f'{confirm}<a href="{ROOT}">取消</a></section>',
                             active="models", email=actor.email)
            manage(db, actor.id, request.state.request_id, model_id, body)
        return RedirectResponse(ROOT, status_code=303, headers=HEADERS)

    @router.post("/{model_id}")
    @router.post("/{model_id}/rename")
    @router.post("/{model_id}/preview")
    @router.post("/{model_id}/rates")
    async def save(request: Request, model_id: UUID):
        try:
            return await run_in_threadpool(apply, request, model_id, await posted(request))
        except ApiError as exc:
            return failure(exc)

    return router
