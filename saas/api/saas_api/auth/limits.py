"""Manage auth request limits in PostgreSQL across API workers."""

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert

from ..errors import ApiError
from ..models import AuthRateLimit
from .service import digest

WINDOW = timedelta(minutes=1)


def allow_attempt(sessions, *buckets: tuple[str, int]) -> None:
    now = datetime.now(UTC)
    window_end = now + WINDOW
    retry_after = 0
    with sessions.begin() as db:
        # Limit cleanup per request, and skip buckets another request is using.
        expired = (
            select(AuthRateLimit.key)
            .where(AuthRateLimit.expires_at <= now)
            .order_by(AuthRateLimit.expires_at, AuthRateLimit.key)
            .limit(50)
            .with_for_update(skip_locked=True)
        )
        db.execute(delete(AuthRateLimit).where(AuthRateLimit.key.in_(expired)))
        for key, max_attempts in sorted(buckets):
            statement = insert(AuthRateLimit).values(key=digest(key), attempts=1, expires_at=window_end)
            expired_window = AuthRateLimit.expires_at <= now
            update = statement.on_conflict_do_update(
                index_elements=[AuthRateLimit.key],
                set_={
                    "attempts": case(
                        (expired_window, 1),
                        (AuthRateLimit.attempts <= max_attempts, AuthRateLimit.attempts + 1),
                        else_=AuthRateLimit.attempts,
                    ),
                    "expires_at": case((expired_window, window_end), else_=AuthRateLimit.expires_at),
                },
            )
            attempts, expiry = db.execute(
                update.returning(AuthRateLimit.attempts, AuthRateLimit.expires_at)
            ).one()
            if attempts > max_attempts:
                retry_after = max(retry_after, math.ceil((expiry - now).total_seconds()))
    if retry_after:
        raise ApiError(429, "rate_limited", "Try again later", {"Retry-After": str(retry_after)})
