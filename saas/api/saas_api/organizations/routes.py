"""Cross-client account context."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials

from ..auth.browser import SESSION_COOKIE
from ..auth.routes import access_token, bearer
from ..auth.service import AuthService
from .context import AccountContext, read_context


def organization_routes(auth: AuthService) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["organizations"])

    @router.get("/context")
    def context(
        request: Request,
        response: Response,
        authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> AccountContext:
        if "authorization" in request.headers:
            account = auth.account(access_token(authorization))
        else:
            account = auth.account(request.cookies.get(SESSION_COOKIE, ""), client="web")
        response.headers["Cache-Control"] = "no-store"
        with auth.sessions() as db:
            return read_context(db, account)

    return router
