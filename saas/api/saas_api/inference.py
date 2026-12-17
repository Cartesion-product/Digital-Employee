"""Server-managed OpenAI-compatible inference with per-attempt audit records."""

import json
from http.client import HTTPException, IncompleteRead
from uuid import UUID

from anyio import CancelScope, to_thread
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse

from .auth.routes import access_token
from .auth.service import AuthService
from .billing import BillingPlan, plan as billing_plan, reserve_for_task
from .catalog import available_models, require_model
from .errors import ApiError
from .model_calls import Recorder
from .providers import resolve, upstream
from .tasks import require_task_access

HEADERS = {"Cache-Control": "no-store"}


def unavailable():
    return ApiError(502, "model_unavailable", "The model service is unavailable")


def prepare(body, model):
    fields = ("messages", "tools", "tool_choice", "temperature", "top_p", "response_format",
              "stream_options", "stop", "max_tokens", "parallel_tool_calls", "presence_penalty",
              "frequency_penalty", "seed", "reasoning_effort", "max_completion_tokens")
    payload = {name: body[name] for name in fields if name in body}
    payload.update(model=model.upstream_model, stream=body.get("stream") is True)
    options = dict(model.parameters)
    include_usage = options.pop("include_usage", None)
    output_cap = options.pop("max_tokens", 4096)
    requested = payload.pop("max_completion_tokens", payload.get("max_tokens"))
    if type(requested) is int and requested > 0:
        output_cap = min(output_cap, requested)
    payload["max_tokens"] = output_cap
    payload.update(options)
    # Keep the user's stream mode and exclude client-controlled endpoint or credential fields.
    if not payload["stream"]:
        payload.pop("stream_options", None)
    elif include_usage is True:
        payload["stream_options"] = {"include_usage": True}
    elif include_usage is False:
        payload.pop("stream_options", None)
    try:
        return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, RecursionError):
        raise ApiError(422, "invalid_model_request", "Invalid request format") from None


class AuditedStream(StreamingResponse):
    def __init__(self, result, trace, media):
        self.result = result
        self.trace = trace
        self.outcome = ("interrupted", "客户端断开连接")
        super().__init__(self.chunks(), media_type=media, headers=HEADERS)

    async def chunks(self):
        try:
            while block := await to_thread.run_sync(self.trace.read, self.result):
                yield block
            self.outcome = ("success", None)
        except (OSError, HTTPException) as exc:
            if isinstance(exc, IncompleteRead):
                self.trace.raw.extend(exc.partial)
            self.outcome = ("interrupted", "等待响应超时" if isinstance(exc, TimeoutError) else "上游连接中断")
            raise

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Starlette may cancel the stream before the generator is entered or resumed.
            with CancelScope(shield=True):
                self.result.close()
                await to_thread.run_sync(self.trace.finish, *self.outcome)


def forward(
    sessions,
    request_id,
    task_id,
    model,
    data,
    streaming,
    *,
    is_test=False,
    owner=None,
    billing: BillingPlan | None = None,
):
    request_id = str(request_id)
    try:
        url, key = resolve(model)
    except ApiError as exc:
        Recorder(
            sessions, request_id, task_id, model, data, streaming, "", is_test=is_test,
            billing=billing, actor_id=getattr(owner, "user_id", None), billing_state="not_sent",
        ).finish("failed", exc.message)
        raise
    reservation_id = None
    if not is_test and owner is not None and billing is not None:
        try:
            reservation_id = reserve_for_task(sessions, owner, billing, request_id)
        except ApiError as exc:
            Recorder(
                sessions,
                request_id,
                task_id,
                model,
                data,
                streaming,
                key,
                billing=billing,
                actor_id=owner.user_id,
                billing_state="denied",
            ).finish("failed", exc.message)
            raise
    trace = Recorder(
        sessions,
        request_id,
        task_id,
        model,
        data,
        streaming,
        key,
        is_test=is_test,
        billing=billing,
        reservation_id=reservation_id,
        actor_id=getattr(owner, "user_id", None),
    )
    media = "text/event-stream" if streaming else "application/json"
    result = None
    try:
        result = upstream(url, key, model.timeout, data)
        trace.headers(result)
        if result.status == 200 and result.getheader("Content-Type", "").lower().split(";")[0].strip() == media:
            if not is_test:
                return AuditedStream(result, trace, media)
            with result:
                while trace.read(result):
                    pass
            trace.finish("success")
            return None
        reason = {
            400: "上游拒绝请求，请核对模型名称和请求参数。",
            401: "上游身份验证失败，请检查 API 密钥。",
            403: "上游拒绝访问，请检查模型权限。",
            404: "上游未找到服务或模型，请检查地址和模型名。",
            429: "上游限流或额度不足。",
        }.get(result.status, "上游返回错误状态" if result.status != 200 else "上游响应类型不匹配")
        while trace.read(result):
            pass
    except (OSError, HTTPException, ValueError) as exc:
        reason = "连接或读取超时" if isinstance(exc, TimeoutError) else "无法完成上游请求"
    if result is not None:
        result.close()
    trace.finish("failed", reason)
    raise unavailable()


def inference_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["models"])

    @router.get("/models")
    def models(response: Response, tenant_id: UUID | None = None, task_id: UUID | None = None,
               token: str = Depends(access_token)):
        account = auth.account(token)
        response.headers.update(HEADERS)
        with auth.sessions() as db:
            if task_id:
                owner = require_task_access(db, account, task_id)
                tenant_id = getattr(owner.space, "tenant_id", None)
            available = available_models(db, account.id, tenant_id)
            return {"default": available[0].code if available else "", "models": [m.code for m in available],
                    "labels": {m.code: m.label for m in available}}

    @router.post("/tasks/{task_id}/chat/completions")
    def complete(request: Request, task_id: UUID, body: dict, token: str = Depends(access_token)):
        account = auth.account(token)
        with auth.sessions() as db:
            owner = require_task_access(db, account, task_id)
            available = available_models(db, account.id, getattr(owner.space, "tenant_id", None))
            model = require_model(available, body.get("model"))
        if not isinstance(body.get("messages"), list) or not body["messages"]:
            raise ApiError(422, "messages_required", "Messages required")
        data = prepare(body, model)
        with auth.sessions() as db:
            billing = billing_plan(db, model, data)
        return forward(
            auth.sessions,
            request.state.request_id,
            task_id,
            model,
            data,
            body.get("stream") is True,
            owner=owner,
            billing=billing,
        )

    return router
