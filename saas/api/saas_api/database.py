"""Connection settings shared by the HTTP service and migrations."""

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import NullPool


def database_url() -> URL:
    value = os.environ.get("SAAS_DATABASE_URL", "")
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise RuntimeError("Set SAAS_DATABASE_URL to a PostgreSQL connection URL.") from None

    if url.drivername != "postgresql+psycopg" or not url.database:
        raise RuntimeError("SAAS_DATABASE_URL must use postgresql+psycopg and name a database.")
    return url


def database_engine(url: URL, *, readiness: bool = False) -> Engine:
    connect_args = {"connect_timeout": 2 if readiness else 5}
    return create_engine(url, connect_args=connect_args, poolclass=NullPool, hide_parameters=True)
