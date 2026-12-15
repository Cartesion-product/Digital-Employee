"""Account, password and session transactions."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from ..errors import ApiError
from ..models import AuthSession, PasswordIdentity, PersonalWorkspace, RefreshToken, User
from .schemas import Account, Credentials, Registration, SessionTokens

ACCESS_TTL = timedelta(minutes=15)
SESSION_TTL = timedelta(days=30)


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def access_session(db: Session, token: str, *, for_logout: bool = False) -> AuthSession:
    lookup = select(AuthSession).where(AuthSession.access_digest == digest(token))
    session = db.scalar(lookup.with_for_update() if for_logout else lookup)
    check_session(session)
    if not for_logout and session.access_expires_at <= datetime.now(UTC):
        raise ApiError(401, "access_expired", "Access token expired")
    return session


def check_session(session: AuthSession | None) -> None:
    if session is None:
        raise ApiError(401, "invalid_token", "Invalid session token")
    if session.revoked_at is not None:
        raise ApiError(401, "session_revoked", "Session has been revoked")
    if session.expires_at <= datetime.now(UTC):
        raise ApiError(401, "session_expired", "Session expired")


def issue_tokens(db: Session, session: AuthSession, now: datetime) -> SessionTokens:
    access_token = token_urlsafe(32)
    refresh_token = token_urlsafe(32)
    session.access_digest = digest(access_token)
    session.access_expires_at = min(now + ACCESS_TTL, session.expires_at)
    db.flush()
    db.add(RefreshToken(session_id=session.id, digest=digest(refresh_token)))
    return SessionTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        access_expires_at=session.access_expires_at,
        session_expires_at=session.expires_at,
    )


class AuthService:
    def __init__(self, engine: Engine):
        self.sessions = sessionmaker(engine)
        self.passwords = PasswordHasher()
        self.dummy_hash = self.passwords.hash(token_urlsafe(32))

    def register(self, registration: Registration) -> Account:
        user_id, workspace_id = uuid4(), uuid4()
        password_hash = self.passwords.hash(registration.password.get_secret_value())
        with self.sessions.begin() as db:
            db.add(User(id=user_id))
            db.flush()
            identity = (
                insert(PasswordIdentity)
                .values(user_id=user_id, email=registration.email, password_hash=password_hash)
                .on_conflict_do_nothing(index_elements=[PasswordIdentity.email])
                .returning(PasswordIdentity.user_id)
            )
            if db.scalar(identity) is None:
                raise ApiError(409, "email_already_registered", "Email is already registered")
            db.add(PersonalWorkspace(id=workspace_id, user_id=user_id))
        return Account(id=user_id, email=registration.email, personal_workspace_id=workspace_id)

    def login(self, credentials: Credentials) -> SessionTokens:
        with self.sessions.begin() as db:
            identity = db.scalar(
                select(PasswordIdentity).where(PasswordIdentity.email == credentials.email)
            )
            password_hash = identity.password_hash if identity else self.dummy_hash
            password = credentials.password.get_secret_value()
            try:
                self.passwords.verify(password_hash, password)
            except VerificationError:
                raise ApiError(401, "invalid_credentials", "Invalid email or password") from None
            if identity is None:
                raise ApiError(401, "invalid_credentials", "Invalid email or password")
            if self.passwords.check_needs_rehash(password_hash):
                identity.password_hash = self.passwords.hash(password)
            now = datetime.now(UTC)
            session = AuthSession(id=uuid4(), user_id=identity.user_id, expires_at=now + SESSION_TTL)
            db.add(session)
            return issue_tokens(db, session, now)

    def account(self, token: str) -> Account:
        with self.sessions() as db:
            session = access_session(db, token)
            identity = db.get_one(PasswordIdentity, session.user_id)
            workspace_id = db.scalars(
                select(PersonalWorkspace.id).where(PersonalWorkspace.user_id == session.user_id)
            ).one()
            return Account(id=session.user_id, email=identity.email, personal_workspace_id=workspace_id)

    def refresh(self, token: str) -> SessionTokens:
        token_digest = digest(token)
        with self.sessions.begin() as db:
            session_id = db.scalar(
                select(RefreshToken.session_id).where(RefreshToken.digest == token_digest)
            )
            if session_id is None:
                raise ApiError(401, "invalid_token", "Invalid session token")
            # Serialize rotation and logout on the same session before reading token state.
            session = db.get(AuthSession, session_id, with_for_update=True)
            check_session(session)
            refresh = db.get_one(RefreshToken, token_digest)
            now = datetime.now(UTC)
            if refresh.used_at is None:
                refresh.used_at = now
                return issue_tokens(db, session, now)
            session.revoked_at = now
            session.revocation_reason = "refresh_replay"
        # The revocation must commit before the caller receives a replay error.
        raise ApiError(401, "refresh_replayed", "Refresh token was already used")

    def logout(self, token: str) -> None:
        with self.sessions.begin() as db:
            session = access_session(db, token, for_logout=True)
            session.revoked_at = datetime.now(UTC)
            session.revocation_reason = "logout"
