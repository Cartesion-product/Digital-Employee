"""One record per upstream attempt. Keep HTTP credentials out of the audit data."""

import json
import logging
from datetime import UTC, datetime
from http.client import IncompleteRead
from time import monotonic
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .billing import BillingPlan, reconcile
from .models import Base
from .vault import seal

logger = logging.getLogger(__name__)


class ModelCall(Base):
    __tablename__ = "model_calls"
    __table_args__ = (
        Index("ix_calls_time", "started_at", "id"),
        Index("ix_calls_task", "task_id", "started_at"),
        Index("ix_calls_model", "code", "started_at"),
        Index("ix_model_calls_reservation", "reservation_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(ForeignKey("task_owners.id"))
    model_id: Mapped[UUID] = mapped_column(ForeignKey("platform_models.id"))
    code: Mapped[str] = mapped_column(String(100))
    provider: Mapped[str] = mapped_column(String(80))
    upstream_model: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int]
    streaming: Mapped[bool]
    is_test: Mapped[bool]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16))
    http_status: Mapped[int | None]
    duration_ms: Mapped[int | None]
    first_byte_ms: Mapped[int | None]
    response_bytes: Mapped[int | None]
    provider_request_id: Mapped[str | None] = mapped_column(String(256))
    response_id: Mapped[str | None] = mapped_column(String(256))
    response_model: Mapped[str | None] = mapped_column(String(256))
    usage: Mapped[dict | None] = mapped_column(JSONB)
    finish_reason: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(String(100))
    rate_id: Mapped[UUID | None] = mapped_column(ForeignKey("model_rates.id"))
    rate_revision: Mapped[int | None]
    input_rate_units: Mapped[int | None] = mapped_column(BigInteger)
    output_rate_units: Mapped[int | None] = mapped_column(BigInteger)
    estimated_units: Mapped[int | None] = mapped_column(BigInteger)
    charged_units: Mapped[int | None] = mapped_column(BigInteger)
    reservation_id: Mapped[UUID | None] = mapped_column(ForeignKey("credit_reservations.id"))
    billing_state: Mapped[str] = mapped_column(String(16), default="unbilled", server_default="unbilled")
    request_body: Mapped[bytes] = mapped_column(deferred=True)
    response_body: Mapped[bytes | None] = mapped_column(deferred=True)


def decode_events(raw: bytes, stream: bool):
    if not stream:
        yield json.loads(raw)
        return
    # SSE events, including JSON split across multiple data lines or network reads.
    lines = []
    for line in raw.splitlines() + [b""]:
        if line.startswith(b"data:"):
            lines.append(line[5:].lstrip())
        elif not line and lines:
            data = b"\n".join(lines).strip()
            lines = []
            if data == b"[DONE]":
                yield "[DONE]"
            elif data:
                yield json.loads(data)


def summary(raw: bytes, stream: bool) -> dict:
    usage, finish, upstream_id, model, error = {}, None, None, None, None
    finished = False
    try:
        for event in decode_events(raw, stream):
            if event == "[DONE]":
                finished = True
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                error = "模型返回错误"
            if isinstance(event.get("id"), str):
                upstream_id = event["id"][:256]
            if isinstance(event.get("model"), str):
                model = event["model"][:256]
            if isinstance(event.get("usage"), dict):
                for detail, key in (("prompt_tokens_details", "cached_tokens"),
                                    ("completion_tokens_details", "reasoning_tokens")):
                    info = event["usage"].get(detail)
                    if isinstance(info, dict) and type(info.get(key)) is int and info[key] >= 0:
                        usage[key] = info[key]
                for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"):
                    count = event["usage"].get(key)
                    if type(count) is int and count >= 0:
                        usage[key] = count
            choices = event.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                reason = choices[0].get("finish_reason")
                if isinstance(reason, str) and reason:
                    finish = reason[:100]
                    finished = True
                if not stream:
                    finished = True
    except (ValueError, RecursionError):
        error = "响应格式异常"
    if not finished and not error:
        error = "流式响应未结束" if stream else "响应缺少结果"
    return {"usage": usage, "finish_reason": finish, "response_id": upstream_id, "response_model": model, "error": error}


class Recorder:
    def __init__(
        self,
        sessions,
        request_id,
        task_id,
        model,
        data,
        streaming,
        key,
        *,
        is_test=False,
        billing: BillingPlan | None = None,
        reservation_id: UUID | None = None,
        actor_id: UUID | None = None,
        billing_state: str | None = None,
    ):
        self.sessions = sessions
        self.id = UUID(request_id)
        self.stream = streaming
        self.key = key.encode()
        self.billing = billing
        self.reservation_id = reservation_id
        self.actor_id = actor_id
        self.is_test = is_test
        self.initial_billing_state = billing_state
        self.finished = False
        self.status = None
        self.upstream_id = None
        self.first = None
        self.raw = bytearray()
        with sessions.begin() as db:
            db.add(ModelCall(
                id=self.id, task_id=task_id, model_id=model.id, revision=model.revision,
                code=model.code, provider=model.provider, upstream_model=model.upstream_model,
                streaming=streaming, is_test=is_test, state="running", started_at=datetime.now(UTC),
                rate_id=billing.rate_id if billing else None,
                rate_revision=billing.rate_revision if billing else None,
                input_rate_units=billing.input_rate_units if billing else None,
                output_rate_units=billing.output_rate_units if billing else None,
                estimated_units=billing.estimated_units if billing else None,
                reservation_id=reservation_id,
                billing_state=billing_state or (
                    "reserved"
                    if reservation_id
                    else ("test" if is_test else ("free" if billing and billing.estimated_units == 0 else "unbilled"))
                ),
                request_body=seal(f"request:{self.id}", self.clean(data)),
            ))
        self.start = monotonic()

    def clean(self, data: bytes) -> bytes:
        if not self.key:
            return data
        escaped = json.dumps(self.key.decode())[1:-1].encode()
        return data.replace(escaped, b"[REDACTED]").replace(self.key, b"[REDACTED]")

    def headers(self, result):
        self.status = result.status
        value = result.getheader("X-Request-ID") or result.getheader("Request-ID")
        if value:
            self.upstream_id = self.clean(value.encode()).decode(errors="replace")[:256]

    def read(self, result):
        block = result.read1(16384)
        if not block and getattr(result, "length", 0):
            raise IncompleteRead(b"", result.length)
        if block:
            if self.first is None:
                self.first = round((monotonic() - self.start) * 1000)
            self.raw.extend(block)
        return block

    def finish(self, state: str, reason: str | None = None):
        if self.finished:
            return
        self.finished = True
        elapsed = round((monotonic() - self.start) * 1000)
        fields = summary(bytes(self.raw), self.stream and self.status == 200)
        raw = self.clean(bytes(self.raw))
        fields["provider_request_id"] = self.upstream_id
        if reason:
            fields["error"] = reason
        if state == "success" and fields["error"]:
            state = "interrupted" if fields["error"] == "流式响应未结束" else "failed"
        for field in ("provider_request_id", "finish_reason", "response_id", "response_model"):
            if fields[field]:
                clean = self.clean(fields[field].encode("utf-8", "replace")).decode(errors="replace")
                fields[field] = clean.replace("\x00", "")[:100 if field == "finish_reason" else 256]
        billing_state = (
            self.initial_billing_state
            or (
                "test"
                if self.is_test
                else (
                    "free"
                    if self.billing is not None and self.billing.estimated_units == 0
                    else ("not_sent" if self.billing is not None and self.reservation_id is None else "unbilled")
                )
            )
        )
        charged_units = None
        if self.reservation_id is not None and self.billing is not None and self.actor_id is not None:
            try:
                billing_state, charged_units = reconcile(
                    self.sessions,
                    self.reservation_id,
                    fields.get("usage"),
                    self.billing,
                    request_id=self.id.hex,
                    actor_id=self.actor_id,
                )
            except Exception as exc:
                logger.error("billing reconciliation failed for model call %s (%s)", self.id.hex, type(exc).__name__)
                # Keep the provider result visible while retaining the reservation for reconciliation.
                billing_state = "unknown"
                charged_units = None
        fields["billing_state"] = billing_state
        fields["charged_units"] = charged_units
        with self.sessions.begin() as db:
            db.execute(update(ModelCall).where(ModelCall.id == self.id).values(
                state=state, http_status=self.status, duration_ms=elapsed, first_byte_ms=self.first,
                finished_at=datetime.now(UTC), response_bytes=len(self.raw),
                response_body=seal(f"response:{self.id}", raw), **fields,
            ))
