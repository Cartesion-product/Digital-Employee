"""Persist the originally authorized payer and department for each SaaS task."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base


class TaskOwner(Base):
    __tablename__ = "task_owners"
    __table_args__ = (
        UniqueConstraint("user_id", "request_id", name="uq_task_owner_request"),
        ForeignKeyConstraint(
            ("tenant_id", "membership_id"), ("memberships.tenant_id", "memberships.id"),
            name="fk_task_owner_membership",
        ),
        ForeignKeyConstraint(
            ("tenant_id", "department_id"), ("departments.tenant_id", "departments.id"),
            name="fk_task_owner_department",
        ),
        CheckConstraint(
            "(personal_workspace_id IS NOT NULL AND tenant_id IS NULL "
            "AND membership_id IS NULL AND department_id IS NULL) OR "
            "(personal_workspace_id IS NULL AND tenant_id IS NOT NULL "
            "AND membership_id IS NOT NULL AND department_id IS NOT NULL)",
            name="ck_task_owner_scope",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    request_id: Mapped[UUID] = mapped_column(Uuid)
    personal_workspace_id: Mapped[UUID | None] = mapped_column(ForeignKey("personal_workspaces.id"))
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    membership_id: Mapped[UUID | None] = mapped_column(Uuid)
    department_id: Mapped[UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
