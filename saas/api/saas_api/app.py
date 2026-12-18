"""Application factory and health endpoints."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .auth.browser import browser_routes
from .auth.desktop import DesktopFlow
from .auth.recovery import RecoveryMail
from .auth.service import AuthService
from .auth.routes import auth_routes
from .credits import credit_routes
from .database import database_engine, database_url
from .errors import error_response, register_request_handling
from .fulfillment import process_pending_fulfillment
from .inference import inference_routes
from .memberships import membership_routes
from .order_routes import order_routes
from .refunds import refund_routes
from .organizations.order_portal import order_portal_routes
from .organizations.call_portal import call_routes
from .organizations.invitations import Invitations
from .organizations.enterprise import enterprise_routes
from .organizations.billing_portal import enterprise_billing_routes
from .organizations.enterprise_members import member_routes
from .organizations.join import invitation_routes
from .organizations.model_access import access_routes
from .organizations.model_portal import model_routes
from .organizations.platform import PlatformTenants
from .organizations.portal import portal_routes
from .organizations.product_portal import product_portal_routes
from .organizations.release_portal import release_portal
from .organizations.resource_portal import resource_portal
from .organizations.refund_portal import refund_portal_routes
from .organizations.reconciliation_portal import reconciliation_routes
from .organizations.routes import organization_routes
from .tasks import task_routes

logger = logging.getLogger(__name__)


async def _fulfillment_worker(stop: asyncio.Event, session_factory) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(process_pending_fulfillment, session_factory)
        except Exception:
            logger.exception("Order fulfillment worker iteration failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            pass


def create_app() -> FastAPI:
    url = database_url()
    engine = database_engine(url, readiness=True)
    migrations = ScriptDirectory(
        str(Path(__file__).resolve().parents[1] / "migrations")
    )
    required_heads = frozenset(migrations.get_heads())
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        stop = asyncio.Event()
        worker = None
        application.state.fulfillment_worker = None
        if os.getenv("SAAS_FULFILLMENT_WORKER") == "1":
            worker = asyncio.create_task(
                _fulfillment_worker(stop, auth.sessions),
                name="saas-order-fulfillment",
            )
            application.state.fulfillment_worker = worker
        try:
            yield
        finally:
            if worker is not None:
                stop.set()
                try:
                    await asyncio.wait_for(worker, timeout=15)
                except TimeoutError:
                    worker.cancel()
                    logger.warning("Order fulfillment worker did not stop in time")
                application.state.fulfillment_worker = None

    app = FastAPI(title="Hermes SaaS API", lifespan=lifespan)
    register_request_handling(app)
    auth = AuthService(database_engine(url))
    desktop = DesktopFlow(auth)
    app.include_router(auth_routes(auth, desktop))
    app.include_router(order_portal_routes(auth))
    app.include_router(refund_portal_routes(auth))
    app.include_router(reconciliation_routes(auth))
    app.include_router(browser_routes(auth, desktop))
    invitations = Invitations(auth, RecoveryMail.from_env())
    tenants = PlatformTenants(auth, invitations)
    app.include_router(organization_routes(auth, invitations, tenants))
    app.include_router(invitation_routes(auth, invitations))
    app.include_router(portal_routes(auth, tenants))
    app.include_router(enterprise_routes(auth))
    app.include_router(enterprise_billing_routes(auth))
    app.include_router(member_routes(auth, invitations))
    app.include_router(task_routes(auth))
    app.include_router(credit_routes(auth))
    app.include_router(model_routes(auth))
    app.include_router(call_routes(auth))
    app.include_router(product_portal_routes(auth))
    app.include_router(order_routes(auth))
    app.include_router(refund_routes(auth))
    app.include_router(membership_routes(auth))
    app.include_router(access_routes(auth))
    app.include_router(release_portal(auth))
    app.include_router(resource_portal(auth))
    app.include_router(inference_routes(auth))

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "live"}

    @app.get("/health/fulfillment")
    def fulfillment_health(request: Request) -> dict[str, str]:
        worker = getattr(request.app.state, "fulfillment_worker", None)
        state = "enabled" if worker is not None and not worker.done() else "disabled"
        return {"status": state}

    @app.get("/health/ready", response_model=dict[str, str])
    def ready(request: Request) -> dict[str, str] | JSONResponse:
        try:
            with engine.connect() as connection:
                connection.execute(text("SET LOCAL statement_timeout = '2s'"))
                connection.execute(text("SELECT 1"))
                current_heads = frozenset(
                    MigrationContext.configure(connection).get_current_heads()
                )
        except SQLAlchemyError:
            return error_response(request, 503, "not_ready", "Service is not ready")
        if current_heads != required_heads:
            return error_response(request, 503, "not_ready", "Service is not ready")
        return {"status": "ready"}

    return app
