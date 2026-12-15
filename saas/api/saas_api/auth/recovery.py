"""Single-use password recovery via a configured SMTP relay."""

import logging
import os
from ssl import create_default_context
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from secrets import token_urlsafe
from smtplib import SMTP, SMTPException
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import select, update

from ..errors import ApiError
from ..models import AuthSession, PasswordIdentity
from .browser_models import DesktopAuthorization, PasswordReset
from .service import AuthService, digest

RESET_TTL = timedelta(minutes=30)
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RecoveryMail:
    host: str
    port: int
    sender: str
    origin: str
    starttls: bool

    @classmethod
    def from_env(cls) -> RecoveryMail | None:
        host = os.environ.get("SAAS_SMTP_HOST")
        if not host:
            return None
        origin = os.environ.get("SAAS_PUBLIC_ORIGIN", "http://127.0.0.1:8010").rstrip("/")
        parsed = urlsplit(origin)
        if (not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment
                or (parsed.scheme != "https" and (parsed.scheme, parsed.hostname) != ("http", "127.0.0.1"))):
            raise RuntimeError("Configure SAAS_PUBLIC_ORIGIN with a valid HTTPS origin or local loopback.")
        return cls(host, int(os.environ.get("SAAS_SMTP_PORT", "1025")),
                   os.environ.get("SAAS_SMTP_FROM", "no-reply@example.com"), origin,
                   os.environ.get("SAAS_SMTP_STARTTLS", "1") == "1")

    def send(self, recipient: str, token: str, *, desktop_flow: UUID | None = None) -> None:
        link = f"{self.origin}/account/reset?token={token}"
        if desktop_flow is not None:
            link += f"&desktop_flow={desktop_flow}"
        self.deliver(recipient, "Reset your Zeroth AI password", f"Reset your password: {link}\nExpires in 30 minutes.")

    def deliver(self, recipient: str, subject: str, body: str) -> None:
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body)
        with SMTP(self.host, self.port, timeout=5) as smtp:
            if self.starttls:
                smtp.starttls(context=create_default_context())
            smtp.send_message(message)


class Recovery:
    def __init__(self, auth: AuthService, mail: RecoveryMail | None):
        self.auth = auth
        self.mail = mail

    def request_reset(self, email: str, *, desktop_flow: UUID | None = None) -> None:
        if self.mail is None:
            raise ApiError(503, "recovery_unavailable", "Password recovery is temporarily unavailable")
        with self.auth.sessions.begin() as db:
            identity = db.scalar(select(PasswordIdentity).where(PasswordIdentity.email == email).with_for_update())
            if identity is None:
                return
            token = token_urlsafe(32)
            db.merge(PasswordReset(
                user_id=identity.user_id, token_digest=digest(token),
                expires_at=datetime.now(UTC) + RESET_TTL,
            ))
            try:
                self.mail.send(email, token, desktop_flow=desktop_flow)
            except (OSError, SMTPException):
                db.rollback()
                logger.warning("Password recovery mail could not be delivered")

    def apply_reset(self, token: str, password: SecretStr) -> None:
        token_digest = digest(token)
        with self.auth.sessions.begin() as db:
            user_id = db.scalar(select(PasswordReset.user_id).where(PasswordReset.token_digest == token_digest))
            if user_id is None:
                raise ApiError(400, "invalid_reset", "Reset link is invalid or expired")
            identity = db.get_one(PasswordIdentity, user_id, with_for_update=True)
            reset = db.get(PasswordReset, user_id)
            now = datetime.now(UTC)
            if reset is None or reset.expires_at <= now or reset.token_digest != token_digest:
                raise ApiError(400, "invalid_reset", "Reset link is invalid or expired")
            identity.password_hash = self.auth.passwords.hash(password.get_secret_value())
            identity.verified_at = now
            db.delete(reset)
            db.execute(update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
                       .values(revoked_at=now, revocation_reason="password_reset"))
            db.execute(update(DesktopAuthorization).where(DesktopAuthorization.user_id == user_id)
                       .values(code_digest=None))
