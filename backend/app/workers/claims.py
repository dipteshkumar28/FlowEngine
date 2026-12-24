import random
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, text

from app.db.session import Session
from app.engine.orchestrator import (
    RUNNABLE_RUNS,
    advance,
    db_now,
    definition,
    publish_task,
    record,
    workflow_is_active,
)
from app.engine.sandbox import execution_restriction
from app.engine.states import run_state, task_state
from app.integrations.catalog import CONNECTORS
from app.models.distributed import TaskAttempt, WorkerHeartbeat
from app.models.execution import Execution, TaskResult
from app.nodes.registry import REGISTRY
from app.queue.config import queue_settings


@dataclass(frozen=True)
class Lease:
    execution_id: UUID
    node_id: str
    owner: UUID
    fence: int
    node: object
    input: object
    inputs: dict
    variables: dict
    workflow_id: UUID
    actor_id: UUID | None
    mode: str


def safe_to_retry(node):
    spec = REGISTRY[node.type, node.version]
    if node.type in {"http-request", "rest-api"}:
        return node.parameters.get("method", "GET") in {"GET", "HEAD"}
    for connector in CONNECTORS:
        if connector.slug == node.type:
            selected = node.parameters.get("operation", next(iter(connector.operations)))
            operation = connector.operations.get(selected) if isinstance(selected, str) else None
            return operation is not None and operation.method == "GET"
    if node.type in {"postgresql", "sqlite", "mssql", "mysql", "mongodb", "redis"}:
        return node.parameters.get("operation", "Read") == "Read"
    if node.type in {"rss", "imap"}:
        return True
    return not spec.asynchronous


async def lock_execution_task(db, execution_id, node_id):
    run = await db.get(Execution, execution_id, with_for_update=True)
    task = await db.get(TaskResult, (execution_id, node_id), with_for_update=True) if run else None
    return run, task


async def capacity(db, run, owner, config):
    query = (
        select(
            func.count(),
            func.count().filter(Execution.workspace_id == run.workspace_id),
            func.count().filter(TaskResult.owner_id == owner),
        )
        .select_from(TaskResult)
        .join(Execution, Execution.id == TaskResult.execution_id)
        .where(
            TaskResult.status == "RUNNING",
        )
    )
    global_count, workspace_count, worker_count = (await db.execute(query)).one()
    return (
        global_count < config.global_concurrency
        and workspace_count < config.workspace_concurrency
        and worker_count < config.worker_concurrency
    )


async def claim_task(execution_id, node_id, generation, owner, config=None):
    config = config or queue_settings()
    async with Session.begin() as db:
        await db.execute(text("SELECT pg_advisory_xact_lock(6830572904109874)"))
        run, task = await lock_execution_task(db, execution_id, node_id)
        if not task or task.generation != generation or task.status not in {"PENDING", "RUNNING"}:
            return "ACK", None
        if task.status == "RUNNING":
            return "PENDING", None
        if run.status not in RUNNABLE_RUNS:
            if run.status in {"PAUSED", "PAUSING"}:
                task.dispatched_at = None
            return "ACK", None
        moment = await db_now(db)
        if task.available_at and task.available_at > moment:
            return "PENDING", None
        if run.deadline_at and moment >= run.deadline_at or not await workflow_is_active(db, run):
            await advance(db, run, when=moment)
            return "ACK", None
        heartbeat = await db.get(WorkerHeartbeat, owner)
        if heartbeat is None or heartbeat.stopped_at or heartbeat.expires_at <= moment:
            return "PENDING", None
        if not await capacity(db, run, owner, config):
            publish_task(db, task, moment + timedelta(seconds=random.uniform(0.5, 1.5)))
            return "ACK", None
        _, graph = await definition(db, run)
        if await execution_restriction(
            db, run.actor_id, run.workspace_id, run.workflow_id, graph, run.trigger, run.mode
        ):
            await advance(db, run, when=moment)
            return "ACK", None
        node = next(item for item in graph.nodes if item.id == node_id)
        if run.status != "RUNNING":
            run_state(run, "RUNNING")
        task_state(task, "RUNNING")
        task.fence += 1
        task.attempts += 1
        task.owner_id = owner
        task.task_lease_until = moment + timedelta(seconds=config.task_lease_seconds)
        db.add(
            TaskAttempt(
                execution_id=run.id,
                node_id=node_id,
                fence=task.fence,
                worker_id=owner,
                state="RUNNING",
                started_at=moment,
            )
        )
        record(db, run, "task.claimed", node_id, fence=task.fence)
        return "CLAIMED", Lease(
            run.id,
            node_id,
            owner,
            task.fence,
            node,
            task.input,
            task.inputs or {},
            {**graph.variables, **run.runtime},
            run.workflow_id,
            run.actor_id,
            run.mode,
        )


def valid_lease(task, lease, now):
    return bool(
        task
        and task.status == "RUNNING"
        and task.owner_id == lease.owner
        and task.fence == lease.fence
        and task.task_lease_until
        and task.task_lease_until > now
    )


async def renew(lease, config=None):
    config = config or queue_settings()
    async with Session.begin() as db:
        run, task = await lock_execution_task(db, lease.execution_id, lease.node_id)
        moment = await db_now(db)
        if not valid_lease(task, lease, moment):
            return "LOST"
        if run.status == "CANCELLING":
            return "CANCEL"
        if run.deadline_at and run.deadline_at <= moment:
            await advance(db, run, when=moment)
            return "LOST"
        worker = await db.get(WorkerHeartbeat, lease.owner)
        if not worker or worker.stopped_at or worker.expires_at <= moment:
            return "LOST"
        task.task_lease_until = moment + timedelta(seconds=config.task_lease_seconds)
        return "VALID"


def defer_retry(db, run, task, now):
    task.retry_count += 1
    task_state(task, "PENDING")
    delay = min(60, 2**task.retry_count) * random.uniform(0.75, 1.25)
    publish_task(db, task, now + timedelta(seconds=delay))
    record(
        db,
        run,
        "task.retry_scheduled",
        task.node_id,
        delay_seconds=round(delay, 2),
        retry=task.retry_count,
    )


async def finalize(
    db,
    run,
    task,
    node,
    moment,
    *,
    outputs=None,
    logs=(),
    error=None,
    classification=None,
    lost=False,
):
    attempt = await db.get(TaskAttempt, (task.execution_id, task.node_id, task.fence))
    maximum = min(2, node.settings.retries, REGISTRY[node.type, node.version].retries)
    can_retry = (safe_to_retry(node) or node.type == "gmail-send" and not lost) and (
        classification == "RETRYABLE"
        and task.retry_count < maximum
        or lost
        and task.retry_count < 2
    )
    if run.status == "CANCELLING":
        task_state(task, "CANCELLED")
        attempt_state = "CANCELLED"
    elif error and can_retry:
        defer_retry(db, run, task, moment)
        attempt_state = "EXPIRED" if lost else "RETRY_SCHEDULED"
    else:
        status = (
            "FAILED_CONTINUED"
            if error and node.settings.on_error == "CONTINUE" and not lost
            else "FAILED"
            if error
            else "SUCCEEDED"
        )
        task_state(task, status)
        task.outputs = {"main": {"error": error}} if status == "FAILED_CONTINUED" else outputs
        task.error = error
        task.logs = list(logs)
        attempt_state = "EXPIRED" if lost else status
        if status == "FAILED":
            publish_task(db, task, moment, dead=True)
    task.owner_id, task.task_lease_until = None, None
    if attempt:
        attempt.state, attempt.error, attempt.classification = attempt_state, error, classification
        attempt.finished_at = moment
    record(
        db,
        run,
        "task." + attempt_state.lower(),
        task.node_id,
        fence=task.fence,
        classification=classification,
    )


async def complete(lease, outputs=None, logs=(), error=None, classification=None):
    async with Session.begin() as db:
        run, task = await lock_execution_task(db, lease.execution_id, lease.node_id)
        moment = await db_now(db)
        if not valid_lease(task, lease, moment):
            return False
        worker = await db.get(WorkerHeartbeat, lease.owner)
        if not worker or worker.stopped_at or worker.expires_at <= moment:
            return False
        if run.deadline_at and run.deadline_at <= moment:
            await advance(db, run, when=moment)
            return False
        await finalize(
            db,
            run,
            task,
            lease.node,
            moment,
            outputs=outputs,
            logs=logs,
            error=error,
            classification=classification,
        )
        await advance(db, run, when=moment)
        return True
