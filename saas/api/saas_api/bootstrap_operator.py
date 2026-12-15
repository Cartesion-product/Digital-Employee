"""Grant the first platform operator from an authenticated server console."""

import argparse
import sys
from getpass import getpass
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import select, text

from .auth.schemas import Credentials
from .auth.service import AuthService
from .database import database_engine, database_url
from .errors import ApiError
from .organizations.management import audit
from .organizations.models import PlatformRole


def initialize_operator(auth: AuthService, credentials: Credentials) -> bool:
    with auth.sessions.begin() as db:
        db.execute(text("SELECT pg_advisory_xact_lock(1594428333)"))
        identity = auth.authenticate(db, credentials)
        operator = db.scalar(select(PlatformRole.user_id).where(PlatformRole.role == "operator").limit(1))
        if operator is not None:
            if db.get(PlatformRole, (identity.user_id, "operator")) is not None:
                return False
            raise ApiError(409, "operator_already_initialized", "A platform operator already exists")
        db.add(PlatformRole(user_id=identity.user_id, role="operator"))
        audit(db, None, identity.user_id, "operator", "platform.operator_initialized", identity.user_id, uuid4().hex)
        return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="An existing Hermes account on the target server")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Run this command interactively so the password is never echoed")
    try:
        credentials = Credentials(email=args.email, password=getpass("Account password: "))
        if initialize_operator(AuthService(database_engine(database_url())), credentials):
            print("Platform operator initialized.")
        else:
            print("This account is already a platform operator.")
    except ApiError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except ValidationError:
        print("Enter a valid account email and password.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
