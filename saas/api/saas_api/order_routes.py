"""Authenticated product, checkout and payment status API."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from starlette.concurrency import run_in_threadpool

from .auth.routes import access_token, bearer
from .auth.schemas import Account
from .auth.service import AuthService
from .errors import ApiError
from .purchases import PurchaseSummary, purchase_summary
from .orders import (
    Checkout,
    OrderView,
    ProductView,
    beneficiary,
    catalog,
    checkout,
    history,
    owned_order,
    record_rejected_payment,
    receive_payment,
    simulate,
    verify_payment,
)


def order_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["orders"])

    def account_for(
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(access_token(authorization))

    Identity = Annotated[Account, Depends(account_for)]

    @router.get("/purchases", response_model=PurchaseSummary)
    def purchases(actor: Identity, tenant_id: UUID | None = None, order_id: UUID | None = None):
        with auth.sessions() as db:
            return purchase_summary(db, actor, tenant_id, order_id)

    @router.get("/products", response_model=list[ProductView])
    def products(actor: Identity, tenant_id: UUID | None = None):
        with auth.sessions() as db:
            beneficiary(db, actor, tenant_id)
            return db.scalars(catalog(tenant_id)).all()

    @router.post("/orders", response_model=OrderView)
    def create(actor: Identity, body: Checkout):
        with auth.sessions.begin() as db:
            return OrderView.model_validate(checkout(db, actor, body))

    @router.get("/orders", response_model=list[OrderView])
    def recent(actor: Identity, tenant_id: UUID | None = None):
        with auth.sessions() as db:
            account_id, _ = beneficiary(db, actor, tenant_id)
            return history(db, actor, account_id)

    @router.get("/orders/{order_id}", response_model=OrderView)
    def status(actor: Identity, order_id: UUID, tenant_id: UUID | None = None):
        with auth.sessions() as db:
            return OrderView.model_validate(owned_order(db, actor, tenant_id, order_id))

    @router.post("/orders/{order_id}/test-payment", response_model=OrderView)
    def test_payment(
        request: Request,
        actor: Identity,
        order_id: UUID,
        result: Literal["paid", "cancelled"],
        tenant_id: UUID | None = None,
    ):
        with auth.sessions.begin() as db:
            return OrderView.model_validate(
                simulate(db, actor, tenant_id, order_id, result, request.state.request_id)
            )

    def confirm(payload: bytes, signature: str, request_id: str):
        notice = verify_payment(payload, signature)
        try:
            with auth.sessions.begin() as db:
                order = receive_payment(db, notice, request_id)
                return {"id": order.id, "payment_status": order.payment_status}
        except ApiError as exc:
            with auth.sessions.begin() as db:
                record_rejected_payment(db, notice, exc.code, request_id)
            raise

    @router.post("/payments/test/callback")
    async def callback(
        request: Request, x_payment_signature: Annotated[str, Header()] = ""
    ):
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > 8192:
                raise ApiError(413, "invalid_payment", "支付通知过长。")
            payload.extend(chunk)
        return await run_in_threadpool(
            confirm, bytes(payload), x_payment_signature, request.state.request_id
        )

    return router
