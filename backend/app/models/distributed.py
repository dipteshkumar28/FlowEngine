from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.account import Base, now
from app.models.execution import Execution


class TaskMessage(Base):
    __tablename__ = "task_outbox"
    __table_args__ = (
        UniqueConstraint(
            "execution_id", "node_id", "generation", "topic", name="uq_task_outbox_dispatch"
        ),
        Index("ix_task_outbox_due", "published_at", "available_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    execution_id: Mapped[UUID] = mapped_column(ForeignKey(Execution.__table__.c.id))
    node_id: Mapped[str] = mapped_column(String(96))
    generation: Mapped[int] = mapped_column()
    topic: Mapped[str] = mapped_column(String(12), default="task")
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stream_id: Mapped[str | None] = mapped_column(String(50))


class TaskAttempt(Base):
    __tablename__ = "task_attempts"

    execution_id: Mapped[UUID] = mapped_column(
        ForeignKey(Execution.__table__.c.id), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    fence: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[UUID] = mapped_column()
    state: Mapped[str] = mapped_column(String(20))
    classification: Mapped[str | None] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(String(400))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(100))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    __table_args__ = (Index("ix_execution_events_run", "execution_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    execution_id: Mapped[UUID] = mapped_column(ForeignKey(Execution.__table__.c.id))
    node_id: Mapped[str | None] = mapped_column(String(96))
    kind: Mapped[str] = mapped_column(String(35))
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExecutionKey(Base):
    __tablename__ = "execution_keys"

    workflow_id: Mapped[UUID] = mapped_column(ForeignKey("workflows.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    execution_id: Mapped[UUID | None] = mapped_column(ForeignKey(Execution.__table__.c.id))


class WorkflowWait(Base):
    __tablename__ = "workflow_waits"
    __table_args__ = (Index("ix_workflow_wait_due", "status", "due_at"),)

    execution_id: Mapped[UUID] = mapped_column(
        ForeignKey(Execution.__table__.c.id), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12), default="WAITING")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parameters: Mapped[dict] = mapped_column(JSONB, default=dict)
    child_id: Mapped[UUID | None] = mapped_column(ForeignKey(Execution.__table__.c.id))


class WorkflowSignal(Base):
    __tablename__ = "workflow_signals"
    __table_args__ = (UniqueConstraint("execution_id", "key", name="uq_execution_signal_key"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    execution_id: Mapped[UUID] = mapped_column(ForeignKey(Execution.__table__.c.id), index=True)
    name: Mapped[str] = mapped_column(String(96))
    key: Mapped[str] = mapped_column(String(64))
    data: Mapped[object] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Compensation(Base):
    __tablename__ = "workflow_compensations"

    execution_id: Mapped[UUID] = mapped_column(
        ForeignKey(Execution.__table__.c.id), primary_key=True
    )
    node_id: Mapped[str] = mapped_column(String(96), primary_key=True)
    workflow_id: Mapped[UUID] = mapped_column()
    version: Mapped[int] = mapped_column()
    trigger: Mapped[str] = mapped_column(String(8))
    snapshot: Mapped[object] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="PENDING")
    child_id: Mapped[UUID | None] = mapped_column(ForeignKey(Execution.__table__.c.id))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
