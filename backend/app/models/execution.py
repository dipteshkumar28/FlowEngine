from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.account import Base, now
from app.models.workspace import WorkflowVersion

RUN_STATES = "'QUEUED', 'RUNNING', 'WAITING', 'PAUSING', 'PAUSED', 'CANCELLING', 'CANCELLED', 'SUCCEEDED', 'FAILED', 'TIMED_OUT'"
TASK_STATES = "'PENDING', 'RUNNING', 'WAITING', 'SUCCEEDED', 'FAILED', 'FAILED_CONTINUED', 'SKIPPED', 'CANCELLED'"


class Execution(Base):
    __tablename__ = "executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workflow_id", "version"],
            [WorkflowVersion.__table__.c.workflow_id, WorkflowVersion.__table__.c.number],
        ),
        CheckConstraint(f"status IN ({RUN_STATES})", name="ck_execution_status"),
        CheckConstraint("mode IN ('TEST','PRODUCTION')", name="ck_execution_mode"),
        Index("ix_execution_queue", "status", "created_at"),
        Index("ix_execution_history", "workflow_id", "created_at"),
        Index("ix_execution_monitoring", "workspace_id", "created_at", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workflow_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column()
    actor_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("executions.id"), index=True)
    mode: Mapped[str] = mapped_column(String(10), default="TEST", server_default="TEST")
    trigger: Mapped[str] = mapped_column(String(8))
    trigger_node: Mapped[str | None] = mapped_column(String(96))
    input: Mapped[object] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="QUEUED")
    error: Mapped[str | None] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[UUID | None]
    active_seconds: Mapped[float] = mapped_column(default=0)
    workspace_id: Mapped[UUID | None] = mapped_column(ForeignKey("workspaces.id"), index=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    origin_id: Mapped[UUID | None] = mapped_column(ForeignKey("executions.id"))
    runtime: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="'{}'")
    revision: Mapped[int] = mapped_column(default=0, server_default="0")
    continuation: Mapped[int] = mapped_column(default=0, server_default="0")


class TaskResult(Base):
    __tablename__ = "task_results"
    __table_args__ = (CheckConstraint(f"status IN ({TASK_STATES})", name="ck_task_status"),)

    execution_id: Mapped[UUID] = mapped_column(ForeignKey("executions.id"), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    input: Mapped[object | None] = mapped_column(JSONB)
    inputs: Mapped[dict | None] = mapped_column(JSONB)
    outputs: Mapped[dict | None] = mapped_column(JSONB)
    logs: Mapped[list] = mapped_column(JSONB, default=list)
    error: Mapped[str | None] = mapped_column(String(400))
    attempts: Mapped[int] = mapped_column(default=0)
    generation: Mapped[int] = mapped_column(default=0, server_default="0")
    fence: Mapped[int] = mapped_column(default=0, server_default="0")
    retry_count: Mapped[int] = mapped_column(default=0, server_default="0")
    owner_id: Mapped[UUID | None] = mapped_column(index=True)
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    task_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
