from datetime import timedelta
from time import monotonic

from redis.exceptions import RedisError
from sqlalchemy import and_, exists, or_, select

from app.db.session import Session
from app.email.gmail_delivery import reconcile_deliveries
from app.engine.durable import advance_saga, resolve_wait
from app.engine.orchestrator import advance, db_now, definition, publish_task, record
from app.engine.states import RUN_TERMINAL
from app.models.distributed import (
    Compensation,
    TaskMessage,
    WorkerHeartbeat,
    WorkflowWait,
)
from app.models.execution import Execution, TaskResult
from app.queue.config import queue_settings
from app.queue.process import main
from app.queue.streams import Streams
from app.workers.claims import finalize

ACTIVE = ("QUEUED", "RUNNING", "WAITING", "PAUSING", "CANCELLING")


async def reconcile(config=None, execution_id=None, streams=None):
    config = config or queue_settings()
    streams = streams or Streams()
    redis_available = True
    async with Session.begin() as db:
        moment = await db_now(db)
        cutoff = moment - timedelta(seconds=config.reconcile_seconds)
        work = exists(
            select(TaskResult.node_id).where(
                TaskResult.execution_id == Execution.id,
                or_(
                    and_(
                        TaskResult.status == "RUNNING",
                        or_(
                            TaskResult.task_lease_until <= moment,
                            exists(
                                select(WorkerHeartbeat.id).where(
                                    WorkerHeartbeat.id == TaskResult.owner_id,
                                    or_(
                                        WorkerHeartbeat.expires_at <= moment,
                                        WorkerHeartbeat.stopped_at.is_not(None),
                                    ),
                                )
                            ),
                        ),
                    ),
                    and_(
                        TaskResult.status == "PENDING",
                        TaskResult.dispatched_at <= cutoff,
                        ~exists(
                            select(TaskMessage.id).where(
                                TaskMessage.execution_id == TaskResult.execution_id,
                                TaskMessage.node_id == TaskResult.node_id,
                                TaskMessage.generation == TaskResult.generation,
                                TaskMessage.topic == "task",
                                TaskMessage.published_at.is_(None),
                            )
                        ),
                    ),
                ),
            )
        )
        waits = exists(
            select(WorkflowWait.node_id).where(
                WorkflowWait.execution_id == Execution.id,
                WorkflowWait.status == "WAITING",
                WorkflowWait.due_at <= moment,
            )
        )
        sagas = exists(
            select(Compensation.node_id).where(
                Compensation.execution_id == Execution.id,
                Compensation.status.in_(["PENDING", "RUNNING"]),
            )
        )
        statement = select(Execution).where(
            or_(
                and_(
                    Execution.status.in_(ACTIVE),
                    or_(
                        work,
                        waits,
                        Execution.deadline_at <= moment,
                        Execution.status.in_(["CANCELLING", "PAUSING"]),
                        and_(Execution.status == "QUEUED", Execution.deadline_at.is_(None)),
                    ),
                ),
                and_(Execution.status.in_(["FAILED", "TIMED_OUT", "CANCELLED"]), sagas),
            )
        )
        if execution_id:
            statement = statement.where(Execution.id == execution_id)
        runs = await db.scalars(
            statement.order_by(Execution.created_at, Execution.id)
            .limit(25)
            .with_for_update(skip_locked=True)
        )
        for run in runs:
            if run.status in RUN_TERMINAL:
                await advance_saga(db, run)
                continue
            version, graph = await definition(db, run)
            nodes = {node.id: node for node in graph.nodes}
            tasks = list(
                await db.scalars(
                    select(TaskResult)
                    .where(
                        TaskResult.execution_id == run.id,
                    )
                    .with_for_update()
                )
            )
            index = {task.node_id: task for task in tasks}
            for task in tasks:
                expired = task.task_lease_until and task.task_lease_until <= moment
                if task.status == "RUNNING" and task.owner_id:
                    owner = await db.get(WorkerHeartbeat, task.owner_id)
                    unavailable = owner is None or owner.stopped_at or owner.expires_at <= moment
                    if expired or unavailable:
                        await finalize(
                            db,
                            run,
                            task,
                            nodes[task.node_id],
                            moment,
                            error="Worker lease ended before a durable result was received",
                            classification="WORKER_LOST",
                            lost=True,
                        )
                if (
                    run.status in {"RUNNING", "WAITING", "QUEUED"}
                    and task.status == "PENDING"
                    and (task.dispatched_at and task.dispatched_at <= cutoff)
                ):
                    message = await db.scalar(
                        select(TaskMessage).where(
                            TaskMessage.execution_id == run.id,
                            TaskMessage.node_id == task.node_id,
                            TaskMessage.generation == task.generation,
                            TaskMessage.topic == "task",
                        )
                    )
                    if (
                        redis_available
                        and message
                        and message.published_at
                        and message.published_at <= cutoff
                    ):
                        try:
                            present = await streams.contains(message)
                        except RedisError:
                            redis_available = False
                            continue
                        if present:
                            task.dispatched_at = moment
                            continue
                        # Redis can lose its entire stream. PostgreSQL still holds the runnable task.
                        publish_task(db, task, moment)
                        record(db, run, "task.redis_reconciled", task.node_id)
            if run.status in {"RUNNING", "WAITING", "QUEUED"} and not (
                run.deadline_at and run.deadline_at <= moment
            ):
                pending = await db.scalars(
                    select(WorkflowWait).where(
                        WorkflowWait.execution_id == run.id,
                        WorkflowWait.status == "WAITING",
                        WorkflowWait.due_at <= moment,
                    )
                )
                for wait in pending:
                    if index[wait.node_id].status == "WAITING":
                        await resolve_wait(db, run, wait, index[wait.node_id], graph, moment)
            await advance(db, run, version, graph, moment, tasks=index)


next_mail_check = 0.0


async def recovery_tick():
    global next_mail_check
    await reconcile()
    current = monotonic()
    if current >= next_mail_check:
        next_mail_check = current + 5
        await reconcile_deliveries()


if __name__ == "__main__":
    main(recovery_tick, interval=0.5, role="recovery")
