"""Application factory and health endpoints."""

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
from .inference import inference_routes
from .order_routes import order_routes
from .organizations.order_portal import order_portal_routes
from .organizations.call_portal import call_routes
from .organizations.invitations import Invitations
from .organizations.enterprise import enterprise_routes
from .organizations.enterprise_members import member_routes
from .organizations.join import invitation_routes
from .organizations.model_access import access_routes
from .organizations.model_portal import model_routes
from .organizations.platform import PlatformTenants
from .organizations.portal import portal_routes
from .organizations.product_portal import product_portal_routes
from .organizations.release_portal import release_portal
from .organizations.resource_portal import resource_portal
from .organizations.routes import organization_routes
from .tasks import task_routes


def create_app() -> FastAPI:
    url = database_url()
    engine = database_engine(url, readiness=True)
    migrations = ScriptDirectory(
        str(Path(__file__).resolve().parents[1] / "migrations")
    )
    required_heads = frozenset(migrations.get_heads())
    app = FastAPI(title="Hermes SaaS API")
    register_request_handling(app)
    auth = AuthService(database_engine(url))
    desktop = DesktopFlow(auth)
    app.include_router(auth_routes(auth, desktop))
    app.include_router(order_portal_routes(auth))
    app.include_router(browser_routes(auth, desktop))
    invitations = Invitations(auth, RecoveryMail.from_env())
    tenants = PlatformTenants(auth, invitations)
    app.include_router(organization_routes(auth, invitations, tenants))
    app.include_router(invitation_routes(auth, invitations))
    app.include_router(portal_routes(auth, tenants))
    app.include_router(enterprise_routes(auth))
    app.include_router(member_routes(auth, invitations))
    app.include_router(task_routes(auth))
    app.include_router(credit_routes(auth))
    app.include_router(model_routes(auth))
    app.include_router(call_routes(auth))
    app.include_router(product_portal_routes(auth))
    app.include_router(order_routes(auth))
    app.include_router(access_routes(auth))
    app.include_router(release_portal(auth))
    app.include_router(resource_portal(auth))
    app.include_router(inference_routes(auth))

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "live"}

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
