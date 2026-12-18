"""Model-rate snapshots and the credit reservation lifecycle for inference."""

import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from .catalog import ModelRate, PlatformModel
from .credits import POINT_SCALE
from .errors import ApiError
from .quota_models import CreditReservation
from .quotas import (
    mark_reservation_unknown,
    reserve_credits,
    reserve_personal_credits,
    settle_reservation,
)


@dataclass(frozen=True)
class BillingPlan:
    rate_id: UUID
    rate_revision: int
    input_rate_units: int
    output_rate_units: int
    estimated_units: int


def _rate_units(value: Decimal) -> int:
    scaled = Decimal(value) * POINT_SCALE
    return int(scaled.to_integral_value(rounding=ROUND_CEILING))


def latest_rate(db, model: PlatformModel, *, at=None) -> ModelRate | None:
    return db.scalar(
        select(ModelRate)
        .where(ModelRate.model_id == model.id, ModelRate.effective_at <= (at if at is not None else func.now()))
        .order_by(ModelRate.effective_at.desc(), ModelRate.revision.desc())
        .limit(1)
    )


def _max_output_tokens(data: bytes, model: PlatformModel) -> int:
    try:
        payload = json.loads(data)
    except (ValueError, RecursionError):
        payload = {}
    requested = payload.get("max_tokens") or payload.get("max_completion_tokens")
    configured = (model.parameters or {}).get("max_tokens")
    value = requested if type(requested) is int else configured
    if type(value) is not int or value <= 0:
        value = 4096
    return min(value, 10_000_000)


def _cost(
    input_tokens: int, output_tokens: int, input_rate_units: int, output_rate_units: int
) -> int:
    weighted_units = input_tokens * input_rate_units + output_tokens * output_rate_units
    return (weighted_units + 999_999) // 1_000_000


def plan(db, model: PlatformModel, data: bytes) -> BillingPlan | None:
    rate = latest_rate(db, model)
    if rate is None:
        return None
    input_rate_units = _rate_units(rate.input_points)
    output_rate_units = _rate_units(rate.output_points)
    # UTF-8 bytes are intentionally conservative for a pre-tokenizer estimate.
    estimated_units = _cost(
        max(1, len(data)),
        _max_output_tokens(data, model),
        input_rate_units,
        output_rate_units,
    )
    if (input_rate_units or output_rate_units) and estimated_units == 0:
        estimated_units = 1
    return BillingPlan(
        rate_id=rate.id,
        rate_revision=rate.revision,
        input_rate_units=input_rate_units,
        output_rate_units=output_rate_units,
        estimated_units=estimated_units,
    )


def actual_units(usage: dict[str, Any] | None, plan: BillingPlan) -> int | None:
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    output_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    if (
        type(input_tokens) is not int
        or input_tokens < 0
        or type(output_tokens) is not int
        or output_tokens < 0
    ):
        return None
    return _cost(
        input_tokens, output_tokens, plan.input_rate_units, plan.output_rate_units
    )


def reserve_for_task(sessions, owner, plan_value: BillingPlan, request_id: str):
    if plan_value.estimated_units <= 0:
        return None
    with sessions.begin() as db:
        if owner.space.kind == "enterprise":
            reservation = reserve_credits(
                db,
                owner.space.tenant_id,
                owner.space.membership_id,
                owner.user_id,
                owner.space.department_id,
                plan_value.estimated_units,
                idempotency_key=request_id,
                request_id=request_id,
            )
        else:
            reservation = reserve_personal_credits(
                db,
                owner.payer_id,
                owner.user_id,
                plan_value.estimated_units,
                idempotency_key=request_id,
                request_id=request_id,
            )
        return reservation.id


def reconcile(
    sessions,
    reservation_id: UUID,
    usage: dict[str, Any] | None,
    plan_value: BillingPlan,
    *,
    request_id: str,
    actor_id: UUID,
) -> tuple[str, int | None]:
    charged = actual_units(usage, plan_value)
    with sessions.begin() as db:
        if charged is None:
            mark_reservation_unknown(db, reservation_id)
            return "unknown", None
        reservation = db.get(CreditReservation, reservation_id)
        if reservation is None:
            raise ApiError(
                503, "reservation_not_found", "Credit reservation is unavailable"
            )
        if charged > reservation.reserved_units:
            mark_reservation_unknown(db, reservation_id)
            return "unknown", None
        settle_reservation(
            db,
            reservation_id,
            charged,
            actor_id=actor_id,
            request_id=request_id,
        )
        return "settled", charged


def mark_unknown(sessions, reservation_id: UUID) -> None:
    with sessions.begin() as db:
        mark_reservation_unknown(db, reservation_id)
