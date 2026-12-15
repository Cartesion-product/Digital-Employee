"""Development connector for a server-managed OpenAI-compatible catalog."""

import json
import os
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse

from .auth.routes import access_token
from .auth.service import AuthService
from .errors import ApiError
from .tasks import require_task_access

HEADERS = {"Cache-Control": "no-store"}
DEFAULT_MODEL = "deepseek-v4.1-flash"
ALLOWED = (DEFAULT_MODEL, "qwen-plus", "qwen-flash")


def unavailable():
    return ApiError(502, "model_unavailable", "The model service is unavailable")


def upstream(body: dict | None = None):
    url = urlsplit(os.getenv("SAAS_MODEL_ORIGIN", ""))
    key = os.getenv("SAAS_MODEL_KEY")
    if (
        not key or url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment
        or not url.hostname.endswith(".maas.aliyuncs.com") or url.path.rstrip("/") != "/compatible-mode/v1"
        or url.port not in (None, 443)
    ):
        raise ApiError(503, "models_disabled", "Model service is not configured")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    connection = HTTPSConnection(url.hostname, url.port, timeout=90 if body else 10)
    path = url.path.rstrip("/")
    try:
        if body is None:
            connection.request("GET", path + "/models", headers=headers)
        else:
            connection.request("POST", path + "/chat/completions", json.dumps(body).encode(), headers)
        result = connection.getresponse()
        if result.status == 200:
            return result
        result.close()
    except (OSError, HTTPException):
        pass
    connection.close()
    raise unavailable()


def catalog() -> list[str]:
    try:
        with upstream() as response:
            data = json.loads(response.read(2_000_000))
            available = {row["id"] for row in data["data"]}
        return [name for name in ALLOWED if name in available]
    except (KeyError, TypeError, ValueError, OSError, HTTPException):
        raise unavailable() from None


def chunks(response):
    with response:
        while block := response.read1(16384):
            yield block


def inference_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["development models"])

    @router.get("/models")
    def models(response: Response, token: str = Depends(access_token)):
        auth.account(token)
        response.headers.update(HEADERS)
        return {"default": DEFAULT_MODEL, "models": catalog()}

    @router.post("/tasks/{task_id}/chat/completions")
    def complete(task_id: UUID, body: dict, token: str = Depends(access_token)):
        account = auth.account(token)
        with auth.sessions() as db:
            require_task_access(db, account, task_id)
        if body.get("model") not in ALLOWED:
            raise ApiError(422, "model_denied", "Select an available model")
        if not isinstance(body.get("messages"), list) or not body["messages"]:
            raise ApiError(422, "messages_required", "Messages required")
        # Keep transport, endpoint and credential selection entirely server-side.
        fields = ("model", "messages", "tools", "tool_choice", "temperature", "top_p",
                  "response_format", "stream_options", "stop", "max_tokens", "parallel_tool_calls")
        payload = {name: body[name] for name in fields if name in body}
        stream = body.get("stream") is True
        payload.update(stream=stream, enable_thinking=False)
        if not stream:
            payload.pop("stream_options", None)
        result = upstream(payload)
        media = "text/event-stream" if stream else "application/json"
        if not result.getheader("Content-Type", "").startswith(media):
            result.close()
            raise unavailable()
        return StreamingResponse(chunks(result), media_type=media, headers=HEADERS)

    return router
