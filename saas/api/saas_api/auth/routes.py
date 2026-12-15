"""HTTP endpoints for a personal account and bearer sessions."""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from .desktop import DesktopExchange, DesktopFlow

from ..errors import ApiError
from .limits import allow_attempt
from .schemas import Account, Credentials, RefreshRequest, Registration, SessionTokens
from .service import AuthService

bearer = HTTPBearer(auto_error=False)


def access_token(
    authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    if authorization is None or not re.fullmatch(r"[A-Za-z0-9_-]{43}", authorization.credentials):
        raise ApiError(401, "invalid_token", "Valid bearer token required")
    return authorization.credentials


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def login_limit(auth: AuthService, request: Request, email: str) -> None:
    ip = client_ip(request)
    allow_attempt(auth.sessions, (f"login:ip:{ip}", 30), (f"login:account-ip:{ip}:{email}", 5),
                  (f"login:account:{email}", 20))


def auth_routes(auth: AuthService, desktop: DesktopFlow) -> APIRouter:
    router = APIRouter(prefix="/auth", tags=["authentication"])

    @router.post("/register", status_code=201)
    def register(registration: Registration, request: Request) -> Account:
        allow_attempt(auth.sessions, (f"register:ip:{client_ip(request)}", 15))
        return auth.register(registration)

    @router.post("/login")
    def login(credentials: Credentials, request: Request, response: Response) -> SessionTokens:
        login_limit(auth, request, credentials.email)
        response.headers["Cache-Control"] = "no-store"
        return auth.login(credentials)

    @router.get("/me")
    def me(token: Annotated[str, Depends(access_token)], response: Response) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return auth.account(token)

    @router.post("/refresh")
    def refresh(body: RefreshRequest, response: Response) -> SessionTokens:
        response.headers["Cache-Control"] = "no-store"
        return auth.refresh(body.refresh_token)

    @router.post("/logout", status_code=204, response_class=Response)
    def logout(token: Annotated[str, Depends(access_token)]) -> None:
        auth.logout(token)

    @router.post("/desktop/token")
    def exchange(body: DesktopExchange, request: Request, response: Response) -> SessionTokens:
        allow_attempt(auth.sessions, (f"exchange:ip:{client_ip(request)}", 30))
        response.headers["Cache-Control"] = "no-store"
        return desktop.exchange(body)

    return router
