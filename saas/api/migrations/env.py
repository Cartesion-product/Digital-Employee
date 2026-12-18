"""Alembic entry point. The database URL comes from the service environment."""

from alembic import context

from saas_api import (
    catalog,
    credits_models,
    membership_models,
    model_calls,
    order_models,
    product_models,
    refund_models,
    quota_models,
    task_models,
)
from saas_api.auth import browser_models  # Register tables for autogenerate.
from saas_api.database import database_engine, database_url
from saas_api.models import Base
from saas_api.organizations import models as organization_models, resource_models


def run_migrations() -> None:
    url = database_url()
    if context.is_offline_mode():
        context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
        return

    with database_engine(url).connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
