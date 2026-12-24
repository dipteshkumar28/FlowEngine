from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from app.engine.orchestrator import definition, enqueue, record
from app.engine.states import RUN_TERMINAL, task_state
from app.engine.values import WorkflowError, bounded, evaluate, integer
from app.models.distributed import WorkflowSignal, WorkflowWait
from app.models.execution import Execution
from app.models.workspace import Project, Workflow, WorkflowVersion, Workspace, WorkspaceMember
from app.nodes.registry import REGISTRY, configuration
from app.schemas.flows import Graph
from app.services.workspaces import project_permissions, workflow_permissions

MAX_CHAIN = 10


def runtime_node(_ctx, _params):
    raise WorkflowError("This node uses durable execution. Run the workflow to activate it.")


async def child_version(db, run, target):
    try:
        workflow_id = UUID(target)
    except (ValueError, TypeError) as exc:
        raise WorkflowError("Choose a workflow in this workspace") from exc
    workflow = await db.scalar(
        select(Workflow)
        .join(Workspace, Workspace.id == Workflow.workspace_id)
        .outerjoin(Project, Project.id == Workflow.project_id)
        .where(
            Workflow.id == workflow_id,
            Workflow.workspace_id == run.workspace_id,
            Workflow.deleted_at.is_(None),
            Workspace.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    if not workflow or not run.actor_id:
        raise WorkflowError("Child workflow is unavailable")
    workspace = await db.get(Workspace, workflow.workspace_id)
    if run.actor_id != workspace.owner_id:
        member = await db.get(WorkspaceMember, (workspace.id, run.actor_id))
        if not member or member.revoked_at:
            raise WorkflowError("Child workflow is unavailable")
        project = await project_permissions(db, workspace.id, run.actor_id)
        direct = await workflow_permissions(db, workspace.id, run.actor_id)
        if (
            member.role not in {"EDITOR", "ADMIN"}
            and project.get(workflow.project_id) != "EDITOR"
            and direct.get(workflow.id) != "EDITOR"
        ):
            raise WorkflowError("Child workflow requires Editor permission")
    return await db.scalar(
        select(WorkflowVersion)
        .where(WorkflowVersion.workflow_id == workflow.id)
        .order_by(WorkflowVersion.number.desc())
        .limit(1)
    )


async def launch_child(db, run, node_id, version, trigger, value, *, purpose="child"):
    if version is None or run.continuation >= MAX_CHAIN:
        raise WorkflowError("Workflow chain limit reached or child version is unavailable")
    if run.mode == "PRODUCTION" and purpose != "continue":
        from app.services.publication import production_version

        version = await production_version(db, version.workflow_id)
    return await enqueue(
        db,
        version,
        Graph.model_validate(version.definition),
        run.actor_id,
        trigger,
        None,
        value,
        parent_id=run.id,
        key=f"{purpose}:{run.id}:{node_id}",
        origin_id=run.origin_id or run.id,
        generation=run.continuation + 1,
        mode=run.mode,
    )


def error_task(task, node, exc):
    state = "FAILED_CONTINUED" if node.settings.on_error == "CONTINUE" else "FAILED"
    task_state(task, state)
    task.error = str(exc)[:400]
    if state == "FAILED_CONTINUED":
        task.outputs = {"main": {"error": task.error}}


async def park(db, run, task, node, graph, now):
    spec = REGISTRY[node.type, node.version]
    task_state(task, "WAITING")
    task.started_at = now
    try:
        params = configuration(
            spec,
            node.parameters,
            {
                "input": task.input,
                "inputs": task.inputs,
                "vars": graph.variables,
                "item": task.input,
            },
        )
        if node.type in {"child-workflow", "continue-as-new", "compensate"}:
            version, _ = await definition(db, run)
            version = (
                version
                if node.type == "continue-as-new"
                else await child_version(db, run, params["workflow_id"])
            )
            if node.type == "compensate":
                await remember_compensation(db, run, task, version, params)
                return
            child = await launch_child(
                db,
                run,
                node.id,
                version,
                params["trigger"],
                task.input,
                purpose="continue" if node.type == "continue-as-new" else "child",
            )
            if node.type == "continue-as-new":
                task_state(task, "SUCCEEDED")
                task.outputs = {}
                record(db, run, "workflow.continued", node.id, next_execution=str(child.id))
                return
            wait = WorkflowWait(
                execution_id=run.id,
                node_id=node.id,
                kind="child",
                child_id=child.id,
                due_at=now + timedelta(seconds=1),
                parameters={},
            )
        else:
            due = now + timedelta(seconds=1)
            if node.type == "delay":
                due = now + timedelta(seconds=integer(params["seconds"], 0, 604800))
            if node.type == "wait-until":
                due = datetime.fromisoformat(params["at"])
                if due.tzinfo is None:
                    raise WorkflowError("Wait Until requires a timezone offset")
            wait = WorkflowWait(
                execution_id=run.id, node_id=node.id, kind=node.type, due_at=due, parameters=params
            )
        existing = await db.get(WorkflowWait, (run.id, node.id))
        if existing:
            existing.kind, existing.status, existing.due_at = wait.kind, "WAITING", wait.due_at
            existing.parameters, existing.child_id = wait.parameters, wait.child_id
        else:
            db.add(wait)
        record(
            db, run, "task.waiting", node.id, kind_of_wait=node.type, due_at=wait.due_at.isoformat()
        )
    except (ValueError, OverflowError) as exc:
        error_task(task, node, exc)
        record(db, run, "task.wait_failed", node.id, error=task.error)


async def resolve_wait(db, run, wait, task, graph, now):
    node = next(item for item in graph.nodes if item.id == task.node_id)
    try:
        result = task.input
        if wait.kind == "child":
            child = await db.get(Execution, wait.child_id)
            if child.status not in RUN_TERMINAL:
                wait.due_at = now + timedelta(seconds=2)
                return
            if child.status != "SUCCEEDED":
                raise WorkflowError("Child workflow ended with " + child.status)
            from app.engine.runner import run_tasks

            tasks = await run_tasks(db, child.id)
            from app.engine.graph import compile_graph

            _, child_graph = await definition(db, child)
            outgoing = compile_graph(child_graph).outgoing
            result = {
                "execution_id": str(child.id),
                "outputs": {
                    key: entry.outputs
                    for key, entry in tasks.items()
                    if entry.status == "SUCCEEDED" and not outgoing.get(key)
                },
            }
        elif wait.kind in {"approval", "wait-condition"}:
            signal_name = wait.parameters["signal"]
            signals = list(
                await db.scalars(
                    select(WorkflowSignal)
                    .where(
                        WorkflowSignal.execution_id == run.id,
                        WorkflowSignal.name == signal_name,
                        WorkflowSignal.consumed_at.is_(None),
                    )
                    .order_by(WorkflowSignal.created_at, WorkflowSignal.id)
                    .limit(25)
                )
            )
            if wait.kind == "approval":
                if not signals:
                    wait.due_at = now + timedelta(seconds=5)
                    return
                signal = signals[0]
                signal.consumed_at = now
                if not isinstance(signal.data, dict) or signal.data.get("approved") is not True:
                    raise WorkflowError("Approval was declined")
            elif not evaluate(
                wait.parameters["condition"],
                {
                    "input": task.input,
                    "vars": {**graph.variables, **run.runtime},
                    "signals": [item.data for item in signals],
                },
            ):
                wait.due_at = now + timedelta(seconds=5)
                return
            else:
                for signal in signals:
                    signal.consumed_at = now
        task.outputs = {"main": bounded(result)}
        task_state(task, "SUCCEEDED")
    except (WorkflowError, ValueError) as exc:
        error_task(task, node, exc)
    wait.status = "COMPLETED"
    record(db, run, "task.wait_resolved", task.node_id, status=task.status)


async def remember_compensation(db, run, task, version, params):
    if version is None:
        raise WorkflowError("Compensation needs a saved workflow version")
    from app.models.distributed import Compensation

    checkpoint = await db.get(Compensation, (run.id, task.node_id))
    if not checkpoint:
        db.add(
            Compensation(
                execution_id=run.id,
                node_id=task.node_id,
                workflow_id=version.workflow_id,
                version=version.number,
                trigger=params["trigger"],
                snapshot=task.input,
            )
        )
    task_state(task, "SUCCEEDED")
    task.outputs = {"main": task.input}
    record(db, run, "saga.compensation_registered", task.node_id)


async def advance_saga(db, run):
    from app.models.distributed import Compensation

    rows = list(
        await db.scalars(
            select(Compensation)
            .where(Compensation.execution_id == run.id)
            .order_by(Compensation.created_at.desc(), Compensation.node_id.desc())
        )
    )
    for item in rows:
        if item.status == "RUNNING":
            child = await db.get(Execution, item.child_id)
            if child.status not in RUN_TERMINAL:
                return
            item.status = "SUCCEEDED" if child.status == "SUCCEEDED" else "FAILED"
            record(db, run, "saga.compensation_finished", item.node_id, status=item.status)
        if item.status == "PENDING":
            try:
                await child_version(db, run, str(item.workflow_id))
                version = await db.get(WorkflowVersion, (item.workflow_id, item.version))
                child = await launch_child(
                    db,
                    run,
                    item.node_id,
                    version,
                    item.trigger,
                    item.snapshot,
                    purpose="compensation",
                )
                item.child_id, item.status = child.id, "RUNNING"
                record(db, run, "saga.compensation_started", item.node_id, child_id=str(child.id))
                return
            except WorkflowError as exc:
                item.status = "FAILED"
                record(db, run, "saga.compensation_failed", item.node_id, error=str(exc))
