"""Short-lived browser grants for the public desktop client."""

import base64
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlencode
from uuid import UUID, uuid4

from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from ..errors import ApiError
from ..models import PasswordIdentity
from .browser_models import DesktopAuthorization
from .schemas import Credentials, SessionTokens, Token
from .service import AuthService, digest

CLIENT_ID = "hermes-desktop"
AUTHORIZE_TTL = timedelta(minutes=10)
CODE_TTL = timedelta(minutes=2)
VERIFIER_PATTERN = r"^[A-Za-z0-9._~-]{43,128}$"
VALUE_PATTERN = r"^[A-Za-z0-9_-]{32,128}$"


class DesktopExchange(BaseModel):
    client_id: str
    redirect_uri: str = Field(max_length=128)
    code: Token
    code_verifier: str = Field(pattern=VERIFIER_PATTERN)


def validate_request(client_id: str, redirect_uri: str, state: str, challenge: str, method: str) -> None:
    loopback = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/auth/callback", redirect_uri)
    if client_id != CLIENT_ID or loopback is None or not 1024 <= int(loopback[1]) <= 65535:
        raise ApiError(400, "invalid_redirect", "Invalid desktop client or callback")
    if method != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge) or not re.fullmatch(VALUE_PATTERN, state):
        raise ApiError(400, "invalid_authorization", "Invalid authorization parameters")


class DesktopFlow:
    def __init__(self, auth: AuthService):
        self.auth = auth

    def begin(self, redirect_uri: str, state: str, challenge: str, browser: str) -> UUID:
        now = datetime.now(UTC)
        expired = (
            select(DesktopAuthorization.id).where(DesktopAuthorization.expires_at <= now)
            .limit(50).with_for_update(skip_locked=True)
        )
        flow_id = uuid4()
        with self.auth.sessions.begin() as db:
            db.execute(delete(DesktopAuthorization).where(DesktopAuthorization.id.in_(expired)))
            db.add(DesktopAuthorization(
                id=flow_id, redirect_uri=redirect_uri, state=state, challenge=challenge,
                browser_digest=digest(browser), expires_at=now + AUTHORIZE_TTL,
            ))
        return flow_id

    def can_resume(self, flow_id: UUID, browser: str) -> bool:
        if not browser:
            return False
        with self.auth.sessions() as db:
            flow = db.get(DesktopAuthorization, flow_id)
            return bool(
                flow is not None and flow.finished_at is None and flow.expires_at > datetime.now(UTC)
                and compare_digest(flow.browser_digest, digest(browser))
            )

    def finish(self, flow_id: UUID, browser: str, credentials: Credentials | None) -> str:
        with self.auth.sessions.begin() as db:
            identity = self.auth.authenticate(db, credentials) if credentials is not None else None
            flow = db.get(DesktopAuthorization, flow_id, with_for_update=True)
            now = datetime.now(UTC)
            if (flow is None or flow.finished_at is not None or flow.expires_at <= now
                    or not compare_digest(flow.browser_digest, digest(browser))):
                raise ApiError(400, "invalid_authorization", "Desktop authorization expired or invalid")
            if identity is None:
                flow.finished_at = now
                result = {"error": "access_denied", "state": flow.state}
            else:
                code = token_urlsafe(32)
                flow.user_id = identity.user_id
                flow.code_digest = digest(code)
                flow.expires_at = now + CODE_TTL
                flow.finished_at = now
                result = {"code": code, "state": flow.state}
            return f"{flow.redirect_uri}?{urlencode(result)}"

    def exchange(self, request: DesktopExchange) -> SessionTokens:
        validate_request(request.client_id, request.redirect_uri, "x" * 43, "x" * 43, "S256")
        proof = base64.urlsafe_b64encode(sha256(request.code_verifier.encode()).digest()).rstrip(b"=")
        with self.auth.sessions.begin() as db:
            user_id = db.scalar(select(DesktopAuthorization.user_id)
                                .where(DesktopAuthorization.code_digest == digest(request.code)))
            if user_id is None or db.get(PasswordIdentity, user_id, with_for_update=True) is None:
                raise ApiError(400, "invalid_grant", "Authorization code or proof is invalid")
            flow = db.scalar(
                select(DesktopAuthorization)
                .where(DesktopAuthorization.code_digest == digest(request.code)).with_for_update()
            )
            if (flow is None or flow.user_id is None or flow.expires_at <= datetime.now(UTC)
                    or request.redirect_uri != flow.redirect_uri
                    or not compare_digest(proof.decode(), flow.challenge)):
                raise ApiError(400, "invalid_grant", "Authorization code or proof is invalid")
            flow.code_digest = None
            return self.auth.start_session(db, flow.user_id, "desktop")
