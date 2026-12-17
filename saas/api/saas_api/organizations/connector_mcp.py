"""Stateless HTTP MCP facade for a single published connector."""

import json
import os
import re
from time import perf_counter
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from secrets import token_urlsafe
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from ..errors import ApiError
from ..vault import unseal
from .connector_auth import invalidate, resolve
from .management import audit, get_tenant
from .models import Membership, Tenant
from .resource_models import ConnectorGrant, ConnectorProxyCredential

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_BYTES = 2 * 1024 * 1024
_SSE_LINE_END = re.compile(rb"\r\n|\r|\n")


class McpRequest(BaseModel):
    jsonrpc: str
    id: str | int | None = None
    method: str
    params: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def limit_payload(self):
        try:
            if len(json.dumps(self.params, allow_nan=False).encode()) > MAX_BYTES:
                raise ValueError("MCP request exceeds the limit")
        except (ValueError, RecursionError):
            raise ValueError("MCP request is invalid or exceeds the limit") from None
        return self


def invalid():
    return ApiError(502, "connector_invalid_response", "连接服务返回了无效结果。")


def read_event_stream(response, expected_id):
    """Read a bounded Streamable HTTP SSE response through its matching JSON-RPC reply."""
    buffer = bytearray()
    total = 0
    data_lines = []

    def parse_event():
        if not data_lines:
            return None
        raw = "\n".join(data_lines).encode("utf-8")
        data_lines.clear()
        if len(raw) > MAX_BYTES:
            raise invalid()
        try:
            event = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise invalid() from None
        if isinstance(event, dict) and event.get("jsonrpc") == "2.0" and event.get("id") == expected_id:
            return event, raw
        return None

    def consume_line(line):
        if not line:
            return parse_event()
        if line.startswith(b":"):
            return None
        field, separator, value = line.partition(b":")
        if field != b"data":
            return None
        if separator and value.startswith(b" "):
            value = value[1:]
        try:
            data_lines.append(value.decode("utf-8"))
        except UnicodeDecodeError:
            raise invalid() from None
        return None

    while total <= MAX_BYTES:
        chunk = response.read1(min(4096, MAX_BYTES + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise invalid()
        buffer.extend(chunk)
        while buffer:
            match = _SSE_LINE_END.search(buffer)
            if match is None:
                break
            if match.group() == b"\r" and match.end() == len(buffer):
                break
            end = match.end()
            if match.group() == b"\r" and buffer[end:end + 1] == b"\n":
                end += 1
            result = consume_line(bytes(buffer[:match.start()]))
            del buffer[:end]
            if result is not None:
                return result
    if buffer:
        if buffer.endswith(b"\r"):
            result = consume_line(bytes(buffer[:-1]))
        else:
            result = consume_line(bytes(buffer))
        if result is not None:
            return result
    result = parse_event()
    if result is not None:
        return result
    raise invalid()


class CustomerSystem:
    """Negotiate an independent upstream session. Never forward client headers or redirects."""

    def __init__(self, url, credential):
        if url not in os.getenv("SAAS_MCP_URLS", "").split():
            raise ApiError(403, "connector_not_approved", "连接地址尚未获平台批准。")
        self.target = urlsplit(url)
        self.headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": "Bearer " + credential.decode("ascii"),
        }
        self.credential = credential

    def send(self, method, params):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if method != "notifications/initialized":
            message["id"] = token_urlsafe(12)
        try:
            payload = json.dumps(message, allow_nan=False).encode()
        except (ValueError, RecursionError):
            raise ApiError(422, "connector_invalid_request", "工具参数无效。") from None
        if len(payload) > MAX_BYTES:
            raise ApiError(413, "connector_request_limit", "工具参数过大。")
        client = HTTPSConnection if self.target.scheme == "https" else HTTPConnection
        connection = client(self.target.hostname, self.target.port, timeout=15)
        try:
            connection.request("POST", self.target.path or "/", payload, self.headers)
            response = connection.getresponse()
            if response.status in (401, 403):
                raise ApiError(403, "connector_upstream_denied", "客户系统拒绝了授权，请重新授权或联系管理员。")
            if response.status not in (200, 202):
                raise ApiError(502, "connector_call_failed", "连接工具调用失败。")
            if "id" not in message:
                return
            content_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if content_type == "text/event-stream":
                body, data = read_event_stream(response, message["id"])
            elif content_type == "application/json":
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise invalid()
                try:
                    body = json.loads(data)
                except (UnicodeDecodeError, ValueError, RecursionError):
                    raise invalid() from None
            else:
                raise invalid()
            if self.credential in data:
                raise invalid()
            if method == "initialize":
                session = response.getheader("Mcp-Session-Id")
                if session:
                    if not re.fullmatch(r"[!-~]{1,512}", session):
                        raise invalid()
                    self.headers["Mcp-Session-Id"] = session
        except (OSError, HTTPException):
            raise ApiError(502, "connector_unreachable", "连接服务暂时不可达。") from None
        finally:
            connection.close()
        try:
            # Reject non-finite numbers and escaped copies of the bearer.
            if self.credential in json.dumps(body, ensure_ascii=False, allow_nan=False).encode():
                raise invalid()
        except (ValueError, RecursionError):
            raise invalid() from None
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or body.get("id") != message["id"]:
            raise invalid()
        result = body.get("result")
        if "error" in body or not isinstance(result, dict) or result.get("isError", False) is not False:
            raise ApiError(502, "connector_call_failed", "客户系统未能完成此操作。")
        return result

    def initialize(self):
        info = self.send("initialize", initialization(PROTOCOLS[0], client=True))
        if info.get("protocolVersion") not in PROTOCOLS:
            raise invalid()
        self.headers["MCP-Protocol-Version"] = info["protocolVersion"]
        self.send("notifications/initialized", {})

    def invoke(self, method, params, allowed):
        result = self.send(method, params)
        if method == "tools/call":
            content = result.get("content")
            if not isinstance(content, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("type"), str)
                for item in content
            ):
                raise invalid()
            return result
        if not isinstance(result.get("tools"), list):
            raise invalid()
        tools = {}
        for item in result["tools"]:
            if not isinstance(item, dict) or item.get("name") not in allowed:
                continue
            schema = item.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise invalid()
            name = item["name"]
            tools[name] = {"name": name, "description": str(item.get("description", name)), "inputSchema": schema}
        return {"tools": list(tools.values())}


def initialization(protocol, *, client=False):
    return {
        "protocolVersion": protocol if protocol in PROTOCOLS else PROTOCOLS[0],
        "capabilities": {} if client else {"tools": {"listChanged": False}},
        "clientInfo" if client else "serverInfo": {"name": "Zeroth AI", "version": "1"},
    }


def credential(access, scope, tool):
    if tool is not None and tool not in access.tools:
        raise ApiError(403, "connector_tool_denied", "此助手未获该工具的使用权限。")
    if not access.status(scope).authorized:
        raise ApiError(403, "connector_authorization_required", "请先完成连接授权。")
    record = access.record
    if isinstance(record, ConnectorGrant):
        return ConnectorGrant, record.id, record.token_ciphertext, "connector-grant"
    return ConnectorProxyCredential, record.id, record.secret_ciphertext, "connector-proxy"


def record_outcome(auth, identity, request_id, action, reason, used=None, elapsed_ms=None):
    tenant_id, actor_id, connector_id, scope = identity
    with auth.sessions.begin() as db:
        if not db.get(Tenant, tenant_id):
            return
        if used:
            # Late upstream denials must not revoke a replacement credential.
            get_tenant(db, tenant_id, lock=True)
            model, key, ciphertext, _ = used
            record = db.get(model, key)
            if record and ciphertext == (record.token_ciphertext if model is ConnectorGrant else record.secret_ciphertext):
                invalidate(record, "upstream_denied")
        role = db.scalar(select(Membership.role).filter_by(
            tenant_id=tenant_id, user_id=actor_id, id=scope.membership_id
        ))
        if role:
            audit(db, tenant_id, actor_id, role, action, connector_id, request_id,
                  reason=(reason + (f" · {elapsed_ms} ms" if elapsed_ms is not None else ""))[:300])


def mcp(auth, tenant_id, actor_id, connector_id, scope, body: McpRequest, request_id):
    method = body.method
    started = perf_counter()
    if body.jsonrpc != "2.0" or (body.id is None) != (method == "notifications/initialized"):
        raise ApiError(400, "connector_invalid_request", "MCP 请求格式无效。")
    identity = tenant_id, actor_id, connector_id, scope
    tool, params, used = None, {}, None
    if method == "tools/call":
        tool = body.params.get("name")
        arguments = body.params.get("arguments", {})
        if not isinstance(tool, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}", tool) or not isinstance(arguments, dict):
            raise ApiError(422, "connector_invalid_request", "工具或参数无效。")
        params = {"name": tool, "arguments": arguments}
    try:
        with auth.sessions() as db:
            access = resolve(db, *identity, invoke=True)
            used = credential(access, scope, tool)
            url = access.version.definition["url"]
        if method == "initialize":
            return initialization(body.params.get("protocolVersion"))
        if method in {"notifications/initialized", "ping"}:
            return {}
        if method not in {"tools/call", "tools/list"}:
            raise ApiError(404, "connector_method_not_found", "MCP 方法不存在。")
        _, key, ciphertext, namespace = used
        client = CustomerSystem(url, unseal(f"{namespace}:{key}", ciphertext))
        client.initialize()
        # Handshake may block. Recheck before dispatch without holding locks across network I/O.
        with auth.sessions() as db:
            access = resolve(db, *identity, invoke=True)
            if used != credential(access, scope, tool):
                raise ApiError(409, "connector_changed", "授权已更新，请重试。")
        result = client.invoke(method, params, access.tools)
    except ApiError as exc:
        denied = exc.code == "connector_upstream_denied"
        action = "connector.upstream_denied" if denied else "connector.denied" if exc.status < 500 else "connector.failed"
        record_outcome(
            auth, identity, request_id, action, f"{tool or method[:48]} · {exc.code}",
            used if denied else None, round((perf_counter() - started) * 1000),
        )
        raise
    if method == "tools/call":
        record_outcome(
            auth, identity, request_id, "connector.called", tool,
            elapsed_ms=round((perf_counter() - started) * 1000),
        )
    elif method == "tools/list":
        record_outcome(
            auth, identity, request_id, "connector.tools_listed", "tools/list",
            elapsed_ms=round((perf_counter() - started) * 1000),
        )
    return result
