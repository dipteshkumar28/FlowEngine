import hashlib
import json
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.engine.graph import compile_graph
from app.engine.runner import choose_roots, run_tasks
from app.engine.sandbox import execution_restriction
from app.engine.states import RUN_TERMINAL, TASK_ACTIVE, run_state, task_state
from app.engine.values import WorkflowError, bounded
from app.models.distributed import (
    ExecutionEvent,
    ExecutionKey,
    TaskAttempt,
    TaskMessage,
    WorkflowWait,
)
from app.models.execution import Execution, TaskResult
from app.models.workspace import Workflow, WorkflowVersion
from app.queue.config import queue_settings
from app.schemas.flows import Graph
from app.services.publication import production_version

RUNNABLE_RUNS = {"QUEUED", "RUNNING", "WAITING"}
DURABLE = {
    "delay",
    "wait-until",
    "wait-condition",
    "approval",
    "child-workflow",
    "continue-as-new",
    "compensate",
}


async def db_now(db):
    return await db.scalar(select(func.clock_timestamp()))


def record(db, run, kind, node=None, **data):
    db.add(ExecutionEvent(execution_id=run.id, node_id=node, kind=kind, data=data))


async def definition(db, run):
    version = await db.get(WorkflowVersion, (run.workflow_id, run.version))
    return version, Graph.model_validate(version.definition)


def publish_task(db, task, when, *, dead=False):
    if not dead:
        task.generation += 1
        task.available_at = when
        task.dispatched_at = when
    db.add(
        TaskMessage(
            execution_id=task.execution_id,
            node_id=task.node_id,
            generation=task.generation,
            topic="dead" if dead else "task",
            available_at=when,
        )
    )


async def enqueue(
    db,
    version,
    graph,
    actor_id,
    trigger,
    trigger_node,
    input_value,
    parent_id=None,
    *,
    key=None,
    origin_id=None,
    generation=0,
    mode="TEST",
):
    workspace_id = await db.scalar(
        select(Workflow.workspace_id).where(Workflow.id == version.workflow_id)
    )
    if error := await execution_restriction(
        db, actor_id, workspace_id, version.workflow_id, graph, trigger, mode
    ):
        raise WorkflowError(error)
    if mode == "PRODUCTION":
        await production_version(db, version.workflow_id, version.number)
    elif mode != "TEST":
        raise WorkflowError("Unknown execution environment")
    plan = compile_graph(graph)
    roots = choose_roots(plan, trigger, trigger_node)
    value = bounded(input_value)
    entry = None
    if key is not None:
        key = hashlib.sha256(key.encode()).hexdigest()
        key = hashlib.sha256(key.encode()).hexdigest()
        fingerprint = hashlib.sha256(
            json.dumps(
                [version.number, trigger, trigger_node, value, mode]
                if mode == "PRODUCTION"
                else [version.number, trigger, trigger_node, value],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        await db.execute(
            insert(ExecutionKey)
            .values(
                workflow_id=version.workflow_id,
                key=key,
                fingerprint=fingerprint,
            )
            .on_conflict_do_nothing()
        )
        entry = await db.get(ExecutionKey, (version.workflow_id, key), with_for_update=True)
        if entry.fingerprint != fingerprint:
            raise WorkflowError("Idempotency key was already used for a different execution")
        if entry.execution_id:
            return await db.get(Execution, entry.execution_id)

    when = await db_now(db)
    run = Execution(
        workflow_id=version.workflow_id,
        workspace_id=workspace_id,
        version=version.number,
        actor_id=actor_id,
        trigger=trigger,
        mode=mode,
        trigger_node=trigger_node,
        input=value,
        parent_id=parent_id,
        origin_id=origin_id,
        continuation=generation,
        deadline_at=when + timedelta(seconds=queue_settings().execution_timeout),
    )
    db.add(run)
    await db.flush()
    tasks = {}
    for node_id in plan.order:
        task = TaskResult(
            execution_id=run.id, node_id=node_id, status="PENDING", generation=0, fence=0
        )
        if node_id not in roots and not plan.incoming.get(node_id):
            task_state(task, "SKIPPED")
        tasks[node_id] = task
    db.add_all(tasks.values())
    if entry:
        entry.execution_id = run.id
    record(db, run, "execution.queued", trigger=trigger)
    await advance(db, run, version, graph, when, plan=plan, tasks=tasks)
    return run


def node_input(task, incoming, tasks, initial):
    inputs = {
        edge.id: tasks[edge.source].outputs[edge.sourceHandle]
        for edge in incoming
        if edge.sourceHandle in (tasks[edge.source].outputs or {})
    }
    if incoming and not inputs:
        task_state(task, "SKIPPED")
        return False
    values = list(inputs.values())
    try:
        task.inputs = bounded(inputs)
        task.input = bounded((values[0] if len(values) == 1 else values) if incoming else initial)
    except WorkflowError as exc:
        task_state(task, "RUNNING")
        task_state(task, "FAILED")
        task.input, task.inputs, task.error = None, None, str(exc)
        return False
    return True


async def advance(db, run, version=None, graph=None, when=None, *, plan=None, tasks=None):
    if run.status in RUN_TERMINAL or run.status == "PAUSED":
        return
    when = when or await db_now(db)
    if not run.deadline_at:
        run.deadline_at = when + timedelta(seconds=queue_settings().execution_timeout)
    tasks = tasks if tasks is not None else await run_tasks(db, run.id)
    if run.status == "CANCELLING":
        if any(task.status == "RUNNING" for task in tasks.values()):
            return
        for task in tasks.values():
            if task.status in TASK_ACTIVE:
                task_state(task, "CANCELLED")
        await expire_waits(db, run)
        run_state(run, "CANCELLED")
        record(db, run, "execution.cancelled")
        return
    if run.status == "PAUSING":
        if not any(task.status == "RUNNING" for task in tasks.values()):
            run_state(run, "PAUSED")
            record(db, run, "execution.paused")
        return
    if not await workflow_is_active(db, run):
        run_state(run, "CANCELLING")
        await advance(db, run, tasks=tasks)
        return
    if version is None:
        version, graph = await definition(db, run)
    assert graph is not None
    if error := await execution_restriction(
        db, run.actor_id, run.workspace_id, run.workflow_id, graph, run.trigger, run.mode
    ):
        run.error = error
        run_state(run, "CANCELLING")
        await advance(db, run, tasks=tasks)
        return
    plan = plan or compile_graph(graph)
    if run.deadline_at and run.deadline_at <= when:
        await conclude(db, run, version, graph, tasks, "TIMED_OUT")
        return
    for node_id in plan.order:
        task = tasks[node_id]
        if task.status != "PENDING" or task.dispatched_at:
            continue
        incoming = plan.incoming.get(node_id, [])
        if any(tasks[edge.source].status in TASK_ACTIVE for edge in incoming):
            continue
        if not node_input(task, incoming, tasks, run.input):
            continue
        node = plan.nodes[node_id]
        if node.type in DURABLE:
            from app.engine.durable import park

            await park(db, run, task, node, graph, when)
        else:
            publish_task(db, task, when)
    active = [task for task in tasks.values() if task.status in TASK_ACTIVE]
    if not active:
        await conclude(
            db,
            run,
            version,
            graph,
            tasks,
            "FAILED" if any(task.status == "FAILED" for task in tasks.values()) else "SUCCEEDED",
        )
    elif all(
        task.status == "WAITING" or task.status == "PENDING" and not task.dispatched_at
        for task in active
    ):
        if run.status != "WAITING":
            run_state(run, "WAITING")
            record(db, run, "execution.waiting")
    elif run.status == "WAITING":
        run_state(run, "RUNNING")


async def workflow_is_active(db, run):
    from app.models.workspace import Project, Workspace

    return (
        await db.scalar(
            select(Workflow.id)
            .join(Workspace, Workspace.id == Workflow.workspace_id)
            .outerjoin(Project, Project.id == Workflow.project_id)
            .where(
                Workflow.id == run.workflow_id,
                Workflow.deleted_at.is_(None),
                Workspace.deleted_at.is_(None),
                Project.deleted_at.is_(None),
            )
        )
        is not None
    )


async def conclude(db, run, version, graph, tasks, status):
    if status == "FAILED":
        run.error = next(
            (task.error for task in tasks.values() if task.status == "FAILED"), "Execution failed"
        )
    elif status == "TIMED_OUT":
        run.error = "Workflow exceeded its deadline"
        for task in tasks.values():
            if task.status in TASK_ACTIVE:
                task_state(task, "CANCELLED")
                task.owner_id = None
                task.task_lease_until = None
    if status == "TIMED_OUT":
        await expire_waits(db, run)
        await db.execute(
            update(TaskAttempt)
            .where(TaskAttempt.execution_id == run.id, TaskAttempt.state == "RUNNING")
            .values(
                state="EXPIRED", classification="WORKFLOW_TIMEOUT", finished_at=await db_now(db)
            )
        )
    run_state(run, status)
    record(db, run, "execution." + status.lower(), error=run.error)
    if status in {"FAILED", "TIMED_OUT"} and run.trigger != "ERROR":
        if any(node.type == "error" for node in graph.nodes):
            if run.mode == "PRODUCTION":
                try:
                    await production_version(db, run.workflow_id, run.version)
                except WorkflowError:
                    record(db, run, "execution.error_trigger_inactive")
                    return
            await enqueue(
                db,
                version,
                graph,
                run.actor_id,
                "ERROR",
                None,
                {"execution_id": str(run.id), "error": run.error},
                parent_id=run.id,
                key=f"error:{run.id}",
                mode=run.mode,
            )


async def expire_waits(db, run):
    await db.execute(
        update(WorkflowWait)
        .where(WorkflowWait.execution_id == run.id, WorkflowWait.status == "WAITING")
        .values(status="CANCELLED")
    )


async def command(db, run, action):
    if action == "PAUSE" and run.status in RUNNABLE_RUNS:
        run_state(run, "PAUSING")
    elif action == "RESUME" and run.status == "PAUSED":
        run_state(run, "QUEUED")
    elif action == "CANCEL" and run.status in RUNNABLE_RUNS | {"PAUSED", "PAUSING"}:
        run_state(run, "CANCELLING")
    else:
        raise WorkflowError(f"Cannot {action.lower()} a {run.status.lower()} execution")
    if action == "CANCEL":
        children = await db.scalars(
            select(Execution)
            .where(
                Execution.parent_id == run.id,
                Execution.status.in_(RUNNABLE_RUNS | {"PAUSED", "PAUSING"}),
            )
            .order_by(Execution.id)
            .with_for_update()
        )
        for child in children:
            await command(db, child, "CANCEL")
    record(db, run, "execution.control", action=action)
    await advance(db, run)


async def redrive(db, run, node_id, *, confirm_side_effect=False):
    if run.status != "FAILED":
        raise WorkflowError("Only failed executions can be redriven")
    if run.mode == "PRODUCTION":
        await production_version(db, run.workflow_id, run.version)
    version, graph = await definition(db, run)
    plan = compile_graph(graph)
    tasks = await run_tasks(db, run.id)
    failed = tasks.get(node_id)
    if failed is None or failed.status != "FAILED":
        raise WorkflowError("Select a failed task")
    from app.workers.claims import safe_to_retry

    if not safe_to_retry(plan.nodes[node_id]) and not confirm_side_effect:
        raise WorkflowError("Confirm that repeating the external operation is safe")
    downstream = {node_id}
    for identifier in plan.order:
        if identifier in downstream:
            downstream.update(edge.target for edge in plan.outgoing.get(identifier, []))
    for identifier in downstream:
        task = tasks[identifier]
        if task.status in {"SUCCEEDED", "FAILED_CONTINUED"}:
            continue
        if task.status in {"FAILED", "SKIPPED", "CANCELLED"}:
            task_state(task, "PENDING")
            task.dispatched_at = None
            task.available_at = None
            task.finished_at = None
            task.error = None
            task.outputs = None
            task.retry_count = 0
    run.error, run.finished_at = None, None
    run.deadline_at = await db_now(db) + timedelta(seconds=queue_settings().execution_timeout)
    run_state(run, "QUEUED")
    record(db, run, "task.redriven", node_id)
    await advance(db, run, version, graph, plan=plan, tasks=tasks)
