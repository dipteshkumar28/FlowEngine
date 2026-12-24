import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.db.session import Session
from app.engine.graph import compile_graph
from app.engine.sandbox import execution_restriction
from app.engine.states import RUN_TERMINAL, TASK_ACTIVE, run_state, task_state
from app.engine.values import WorkflowError, bounded
from app.models.account import now
from app.models.execution import Execution, TaskResult
from app.models.workspace import Workflow, WorkflowVersion
from app.nodes.registry import REGISTRY, execute
from app.schemas.flows import Graph

logger = logging.getLogger("flowengine")
MAX_RUN_SECONDS = 180
MAX_PARALLEL_NODES = 6
MAX_PARALLEL_RUNS = 4

CONTROL = {
    "PAUSE": {"QUEUED": "PAUSED", "RUNNING": "PAUSING"},
    "RESUME": {"PAUSED": "QUEUED"},
    "CANCEL": {
        "QUEUED": "CANCELLED",
        "PAUSED": "CANCELLED",
        "RUNNING": "CANCELLING",
        "PAUSING": "CANCELLING",
    },
}


def choose_roots(plan, trigger, trigger_node=None):
    roots = [node_id for node_id in plan.order if not plan.incoming.get(node_id)]
    triggers = {
        node_id: REGISTRY[plan.nodes[node_id].type, plan.nodes[node_id].version].trigger
        for node_id in roots
    }
    selected = {node_id for node_id, kind in triggers.items() if kind == trigger}
    if trigger == "MANUAL" and not any(triggers.values()):
        selected = set(roots)
    if trigger_node:
        selected.intersection_update({trigger_node})
    if not selected:
        raise WorkflowError(f"The workflow has no matching {trigger.lower()} entry node")
    return selected


async def enqueue(db, version, graph, actor_id, trigger, trigger_node, input_value, parent_id=None):
    workspace_id = await db.scalar(
        select(Workflow.workspace_id).where(Workflow.id == version.workflow_id)
    )
    if error := await execution_restriction(
        db, actor_id, workspace_id, version.workflow_id, graph, trigger, "TEST"
    ):
        raise WorkflowError(error)
    plan = compile_graph(graph)
    roots = choose_roots(plan, trigger, trigger_node)
    run = Execution(
        workflow_id=version.workflow_id,
        workspace_id=workspace_id,
        version=version.number,
        actor_id=actor_id,
        trigger=trigger,
        trigger_node=trigger_node,
        input=bounded(input_value),
        parent_id=parent_id,
    )
    db.add(run)
    await db.flush()
    for node_id in plan.order:
        task = TaskResult(execution_id=run.id, node_id=node_id, status="PENDING")
        if node_id not in roots and not plan.incoming.get(node_id):
            task_state(task, "SKIPPED")
        db.add(task)
    return run


async def run_tasks(db, execution_id):
    return {
        task.node_id: task
        for task in await db.scalars(
            select(TaskResult).where(TaskResult.execution_id == execution_id)
        )
    }


async def control(db, run, action):
    status = CONTROL[action].get(run.status)
    if status is None:
        raise WorkflowError(f"Cannot {action.lower()} a {run.status.lower()} execution")
    run_state(run, status)
    if status == "CANCELLED":
        for task in (await run_tasks(db, run.id)).values():
            if task.status in TASK_ACTIVE:
                task_state(task, "CANCELLED")


async def claim(execution_id=None):
    async with Session.begin() as db:
        waiting = select(Execution).where(Execution.status == "QUEUED")
        if execution_id is not None:
            waiting = waiting.where(Execution.id == execution_id)
        run = await db.scalar(
            waiting.order_by(Execution.created_at, Execution.id)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not run:
            return None
        run_state(run, "RUNNING")
        run.worker_id = uuid4()
        run.lease_until = now() + timedelta(seconds=MAX_RUN_SECONDS + 45)
        return run.id, run.worker_id


def runnable(tasks, plan, initial_input):
    jobs = []
    for node_id in plan.order:
        task = tasks[node_id]
        if task.status != "PENDING":
            continue
        incoming = plan.incoming.get(node_id, [])
        if any(tasks[edge.source].status in TASK_ACTIVE for edge in incoming):
            continue
        inputs = {
            edge.id: tasks[edge.source].outputs[edge.sourceHandle]
            for edge in incoming
            if edge.sourceHandle in (tasks[edge.source].outputs or {})
        }
        if incoming and not inputs:
            task_state(task, "SKIPPED")
            continue
        value = list(inputs.values())
        task.inputs = inputs
        task.input = (value[0] if len(value) == 1 else value) if incoming else initial_input
        try:
            bounded(inputs)
            bounded(task.input)
        except WorkflowError as error:
            task_state(task, "RUNNING")
            task_state(task, "FAILED")
            task.error = str(error)
            task.input, task.inputs = None, None
            continue
        task_state(task, "RUNNING")
        jobs.append((node_id, task.input, inputs))
        if len(jobs) == MAX_PARALLEL_NODES:
            break
    return jobs


async def finish(db, run, plan, tasks, version, graph, status, elapsed):
    if status in {"FAILED", "TIMED_OUT", "CANCELLED"}:
        for task in tasks.values():
            if task.status in TASK_ACTIVE:
                task_state(task, "CANCELLED")
    run.active_seconds += elapsed
    run_state(run, status)
    run.worker_id = None
    run.lease_until = None
    if status == "FAILED" and not run.error:
        run.error = next(
            (task.error for task in tasks.values() if task.status == "FAILED"), "Execution failed"
        )
    if status == "TIMED_OUT":
        run.error = "Workflow exceeded its execution time limit"
    if status in {"FAILED", "TIMED_OUT"} and run.trigger != "ERROR":
        if any(
            REGISTRY[node.type, node.version].trigger == "ERROR" for node in plan.nodes.values()
        ):
            await enqueue(
                db,
                version,
                graph,
                run.actor_id,
                "ERROR",
                None,
                {"execution_id": str(run.id), "error": run.error},
                run.id,
            )


async def current_control(execution_id, worker_id):
    async with Session() as db:
        return await db.scalar(
            select(Execution.status).where(
                Execution.id == execution_id, Execution.worker_id == worker_id
            )
        )


async def save_results(execution_id, worker_id, results):
    async with Session.begin() as db:
        run = await db.get(Execution, execution_id, with_for_update=True)
        if run.worker_id != worker_id or run.status == "CANCELLING":
            return
        for node_id, (outputs, logs, attempts, error, on_error) in results:
            task = await db.get(TaskResult, (execution_id, node_id))
            status = (
                "SUCCEEDED"
                if not error
                else "FAILED_CONTINUED"
                if on_error == "CONTINUE"
                else "FAILED"
            )
            task_state(task, status)
            task.logs, task.attempts, task.error = logs, attempts, error
            task.outputs = {"main": {"error": error}} if status == "FAILED_CONTINUED" else outputs


async def run_node(node, value, inputs, variables):
    outputs, logs, attempts, error = await execute(node, value, inputs, variables)
    return outputs, logs, attempts, error, node.settings.on_error


async def run_wave(execution_id, worker_id, plan, jobs, variables, deadline):
    pending = {
        asyncio.create_task(run_node(plan.nodes[node_id], value, inputs, variables)): node_id
        for node_id, value, inputs in jobs
    }
    try:
        while pending:
            if asyncio.get_running_loop().time() >= deadline:
                return "TIMED_OUT"
            status = await current_control(execution_id, worker_id)
            if status in {None, "CANCELLING"}:
                return "CANCELLED"
            done, _ = await asyncio.wait(pending, timeout=0.2, return_when=asyncio.FIRST_COMPLETED)
            if done:
                await save_results(
                    execution_id, worker_id, [(pending.pop(job), job.result()) for job in done]
                )
    finally:
        for job in pending:
            job.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    return None


async def run_claimed(execution_id, worker_id):
    clock = asyncio.get_running_loop().time
    start = clock()
    async with Session() as db:
        run = await db.get(Execution, execution_id)
        version = await db.get(WorkflowVersion, (run.workflow_id, run.version))
        graph = Graph.model_validate(version.definition)
        deadline = start + max(0, MAX_RUN_SECONDS - run.active_seconds)
    plan = compile_graph(graph)
    stopped = None
    while True:
        async with Session.begin() as db:
            run = await db.get(Execution, execution_id, with_for_update=True)
            if run.worker_id != worker_id or run.status in RUN_TERMINAL:
                return
            version = await db.get(WorkflowVersion, (run.workflow_id, run.version))
            tasks = await run_tasks(db, execution_id)
            if error := await execution_restriction(
                db, run.actor_id, run.workspace_id, run.workflow_id, graph, run.trigger, run.mode
            ):
                run.error = error
                if run.status != "CANCELLING":
                    run_state(run, "CANCELLING")
                stopped = "CANCELLED"
            if run.status == "CANCELLING":
                stopped = "CANCELLED"
            elif not stopped and clock() >= deadline:
                stopped = "TIMED_OUT"
            if stopped:
                await finish(db, run, plan, tasks, version, graph, stopped, clock() - start)
                return
            if run.status == "PAUSING":
                await finish(db, run, plan, tasks, version, graph, "PAUSED", clock() - start)
                return
            jobs = runnable(tasks, plan, run.input)
            if not jobs:
                status = (
                    "FAILED"
                    if any(task.status == "FAILED" for task in tasks.values())
                    else "SUCCEEDED"
                )
                await finish(db, run, plan, tasks, version, graph, status, clock() - start)
                return
        stopped = await run_wave(execution_id, worker_id, plan, jobs, graph.variables, deadline)


async def fail_lost_worker(db, run):
    for task in (await run_tasks(db, run.id)).values():
        if task.status in TASK_ACTIVE:
            task_state(task, "CANCELLED")
    run_state(run, "CANCELLED" if run.status == "CANCELLING" else "FAILED")
    run.error = "The execution worker stopped before completing this run"
    run.worker_id = None
    run.lease_until = None


async def reap():
    async with Session.begin() as db:
        runs = await db.scalars(
            select(Execution)
            .where(
                Execution.status.in_(["RUNNING", "PAUSING", "CANCELLING"]),
                Execution.lease_until < now(),
            )
            .with_for_update(skip_locked=True)
            .limit(20)
        )
        for run in runs:
            await fail_lost_worker(db, run)


async def guarded_run(execution_id, worker_id):
    try:
        await run_claimed(execution_id, worker_id)
    except asyncio.CancelledError:
        async with Session.begin() as db:
            run = await db.get(Execution, execution_id, with_for_update=True)
            if run.worker_id == worker_id and run.status not in RUN_TERMINAL:
                await fail_lost_worker(db, run)
        raise
    except Exception:
        logger.error("workflow_execution_failed execution_id=%s", execution_id)
        async with Session.begin() as db:
            run = await db.get(Execution, execution_id, with_for_update=True)
            if run.worker_id == worker_id and run.status not in RUN_TERMINAL:
                await fail_lost_worker(db, run)


async def serve():
    active = set()
    try:
        while True:
            completed = {job for job in active if job.done()}
            if completed:
                await asyncio.gather(*completed, return_exceptions=True)
                active.difference_update(completed)
            try:
                await reap()
                while len(active) < MAX_PARALLEL_RUNS:
                    claimed = await claim()
                    if not claimed:
                        break
                    active.add(asyncio.create_task(guarded_run(*claimed)))
            except Exception:
                logger.warning("execution_queue_unavailable")
            await asyncio.sleep(0.25)
    finally:
        for job in active:
            job.cancel()
        await asyncio.gather(*active, return_exceptions=True)
