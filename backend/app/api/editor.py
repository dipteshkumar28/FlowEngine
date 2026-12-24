from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select

from app.core.redis import limit
from app.core.security import require_csrf
from app.email.gmail_delivery import GmailRuntime
from app.engine.graph import compile_graph
from app.engine.orchestrator import command, enqueue
from app.engine.runner import run_tasks
from app.engine.sandbox import SANDBOX_REQUIRED, execution_restriction, is_sandbox_node
from app.engine.templates import TEMPLATES
from app.engine.values import WorkflowError, bounded
from app.integrations.http_runtime import HttpRuntime
from app.integrations.resource_runtime import ResourceRuntime
from app.models.execution import Execution
from app.models.workspace import Workflow, WorkflowVersion
from app.nodes.registry import REGISTRY, SPECS, configuration, describe, execute
from app.queue.config import queue_settings
from app.schemas.flows import DuplicateWorkflow, Graph, RunControl, SaveGraph, StartRun, TestNode
from app.services.accounts import DB, Auth, require_google
from app.services.publication import production_version
from app.services.workspaces import activity, authorize, workflow_view

router = APIRouter(tags=["editor"])
FLOW = "/workspaces/{workspace_id}/workflows/{workflow_id}"
write = [Depends(require_csrf)]


async def workflow_access(db, auth, workspace_id, workflow_id, action, edit=False, lock=False):
    return await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation=action,
        workflow_id=workflow_id,
        minimum="EDITOR" if edit else "VIEWER",
        write=lock,
    )


async def version_of(db, workflow_id, number=None):
    query = select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow_id)
    if number is None:
        query = query.order_by(WorkflowVersion.number.desc()).limit(1)
    else:
        query = query.where(WorkflowVersion.number == number)
    version = await db.scalar(query)
    if not version:
        raise HTTPException(404, "Workflow version is unavailable")
    return version


def show_version(version, include_graph=False):
    result = {
        "number": version.number,
        "created_at": version.created_at,
        "author_id": version.author_id,
    }
    if include_graph:
        result["graph"] = Graph.model_validate(version.definition).model_dump(mode="json")
    return result


def validated(graph):
    try:
        return compile_graph(graph)
    except WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/node-library")
async def library(auth: Auth):
    return [describe(spec) for spec in SPECS]


@router.get("/workflow-templates")
async def templates(auth: Auth):
    return TEMPLATES


@router.get(FLOW + "/graph")
async def latest_graph(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    await workflow_access(db, auth, workspace_id, workflow_id, "version.read")
    return show_version(await version_of(db, workflow_id), True)


@router.get(FLOW + "/versions")
async def versions(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    await workflow_access(db, auth, workspace_id, workflow_id, "version.list")
    rows = await db.scalars(
        select(WorkflowVersion)
        .where(WorkflowVersion.workflow_id == workflow_id)
        .order_by(WorkflowVersion.number.desc())
        .limit(100)
    )
    return [show_version(row) for row in rows]


@router.get(FLOW + "/versions/{number}")
async def get_version(workspace_id: UUID, workflow_id: UUID, number: int, db: DB, auth: Auth):
    await workflow_access(db, auth, workspace_id, workflow_id, "version.read")
    return show_version(await version_of(db, workflow_id, number), True)


@router.post(FLOW + "/versions", dependencies=write)
async def save_version(workspace_id: UUID, workflow_id: UUID, data: SaveGraph, db: DB, auth: Auth):
    access = await workflow_access(
        db, auth, workspace_id, workflow_id, "version.save", edit=True, lock=True
    )
    plan = validated(data.graph)
    for node in plan.nodes.values():
        configuration(REGISTRY[node.type, node.version], node.parameters)
    latest = await version_of(db, workflow_id)
    definition = data.graph.model_dump(mode="json")
    if definition == Graph.model_validate(latest.definition).model_dump(mode="json"):
        return show_version(latest, True)
    if data.base_version != latest.number:
        raise HTTPException(
            409, "The workflow changed in another session. Reload the latest version before saving."
        )
    version = WorkflowVersion(
        workflow_id=workflow_id,
        number=latest.number + 1,
        definition=definition,
        author_id=access.actor_id,
    )
    db.add(version)
    activity(
        db,
        workspace_id,
        access.actor_id,
        "workflow.version_created",
        workflow_id,
        version=version.number,
    )
    await db.commit()
    return show_version(version, True)


@router.post(FLOW + "/validate", dependencies=write)
async def validate_graph(workspace_id: UUID, workflow_id: UUID, data: Graph, db: DB, auth: Auth):
    await workflow_access(db, auth, workspace_id, workflow_id, "version.validate", edit=True)
    plan = validated(data)
    try:
        for node in plan.nodes.values():
            configuration(REGISTRY[node.type, node.version], node.parameters)
    except WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"order": plan.order, "nodes": len(plan.nodes), "graph": data.model_dump(mode="json")}


@router.post(FLOW + "/duplicate", dependencies=write, status_code=201)
async def duplicate(
    workspace_id: UUID, workflow_id: UUID, data: DuplicateWorkflow, db: DB, auth: Auth
):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="workflow.duplicate",
        workflow_id=workflow_id,
        minimum="ADMIN",
        write=True,
    )
    source = access.workflows[workflow_id][0]
    version = await version_of(db, workflow_id)
    flow = Workflow(
        workspace_id=workspace_id,
        project_id=source.project_id,
        name=data.name,
        description=source.description,
        owner_id=access.workspace.owner_id,
        created_by=access.actor_id,
    )
    db.add(flow)
    await db.flush()
    db.add(
        WorkflowVersion(
            workflow_id=flow.id, number=1, definition=version.definition, author_id=access.actor_id
        )
    )
    access.workflows[flow.id] = (flow, access.role)
    activity(db, workspace_id, access.actor_id, "workflow.duplicated", flow.id)
    await db.commit()
    return workflow_view(flow, access)


@router.post(FLOW + "/test-node", dependencies=write)
async def test_node(
    workspace_id: UUID, workflow_id: UUID, data: TestNode, request: Request, db: DB, auth: Auth
):
    await workflow_access(db, auth, workspace_id, workflow_id, "workflow.test", edit=True)
    await limit(request, "workflow-test", 60, identity=str(auth[0].id))
    plan = validated(data.graph)
    if data.node_id not in plan.nodes:
        raise HTTPException(422, "Select a node in this graph")
    node = plan.nodes[data.node_id]
    if not auth[0].trusted_google and not is_sandbox_node(node):
        raise HTTPException(403, SANDBOX_REQUIRED)
    await db.commit()
    try:
        value = bounded(data.input)
        http = HttpRuntime(node, "TEST", workflow_id, auth[0].id)
        outputs, logs, attempts, error = await execute(
            node,
            value,
            {},
            data.graph.variables,
            http=http,
            gmail=GmailRuntime(node.id, "TEST", auth[0].id),
            resource=ResourceRuntime(node, "TEST", workflow_id, auth[0].id),
        )
    except WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "status": "FAILED" if error else "SUCCEEDED",
        "input": value,
        "outputs": outputs,
        "logs": logs,
        "attempts": attempts,
        "error": error,
    }


def run_view(run):
    return {
        key: getattr(run, key)
        for key in (
            "id",
            "version",
            "workflow_id",
            "trigger",
            "mode",
            "status",
            "parent_id",
            "created_at",
            "started_at",
            "finished_at",
            "error",
        )
    }


async def execution_of(db, workflow_id, execution_id, lock=False):
    statement = select(Execution).where(
        Execution.id == execution_id, Execution.workflow_id == workflow_id
    )
    run = await db.scalar(statement.with_for_update() if lock else statement)
    if not run:
        raise HTTPException(404, "Execution is unavailable")
    return run


@router.post(FLOW + "/executions", dependencies=write, status_code=202)
async def start_execution(
    workspace_id: UUID, workflow_id: UUID, data: StartRun, request: Request, db: DB, auth: Auth
):
    if data.mode == "PRODUCTION":
        require_google(auth[0])
    access = await workflow_access(
        db, auth, workspace_id, workflow_id, "execution.create", edit=True
    )
    await limit(
        request, "workflow-execute", queue_settings().execution_rate, identity=str(access.actor_id)
    )
    key = request.headers.get("idempotency-key")
    if key is not None and (not key or len(key) > 128 or not key.isascii()):
        raise HTTPException(400, "Use an ASCII Idempotency-Key of up to 128 characters")
    try:
        version = (
            await production_version(db, workflow_id, data.version)
            if data.mode == "PRODUCTION"
            else await version_of(db, workflow_id, data.version)
        )
        graph = Graph.model_validate(version.definition)
        if error := await execution_restriction(
            db, auth[0].id, workspace_id, workflow_id, graph, data.trigger, data.mode
        ):
            raise HTTPException(403, error)
        run = await enqueue(
            db,
            version,
            graph,
            access.actor_id,
            data.trigger,
            data.node_id,
            data.input,
            key=f"manual:{access.actor_id}:{data.mode}:{key}"
            if key and data.mode == "PRODUCTION"
            else f"manual:{access.actor_id}:{key}"
            if key
            else None,
            mode=data.mode,
        )
    except WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    activity(db, workspace_id, access.actor_id, "execution.queued", run.id)
    await db.commit()
    return run_view(run)


@router.get(FLOW + "/executions")
async def list_executions(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    await workflow_access(db, auth, workspace_id, workflow_id, "execution.list")
    runs = await db.scalars(
        select(Execution)
        .where(Execution.workflow_id == workflow_id)
        .order_by(Execution.created_at.desc())
        .limit(50)
    )
    return [run_view(run) for run in runs]


@router.get(FLOW + "/executions/{execution_id}")
async def get_execution(
    workspace_id: UUID, workflow_id: UUID, execution_id: UUID, db: DB, auth: Auth
):
    await workflow_access(db, auth, workspace_id, workflow_id, "execution.read")
    run = await execution_of(db, workflow_id, execution_id)
    tasks = await run_tasks(db, run.id)
    version = await version_of(db, workflow_id, run.version)
    graph = Graph.model_validate(version.definition)
    return {
        **run_view(run),
        "input": run.input,
        "tasks": [
            {
                key: getattr(tasks[node.id], key)
                for key in (
                    "node_id",
                    "status",
                    "input",
                    "inputs",
                    "outputs",
                    "logs",
                    "error",
                    "attempts",
                    "started_at",
                    "finished_at",
                )
            }
            | {"label": node.label or node.type}
            for node in graph.nodes
            if node.id in tasks
        ],
    }


@router.post(FLOW + "/executions/{execution_id}/control", dependencies=write)
async def control_execution(
    workspace_id: UUID, workflow_id: UUID, execution_id: UUID, data: RunControl, db: DB, auth: Auth
):
    access = await workflow_access(
        db, auth, workspace_id, workflow_id, "execution.control", edit=True
    )
    run = await execution_of(db, workflow_id, execution_id, lock=True)
    if data.action == "RESUME" and not auth[0].trusted_google:
        version = await version_of(db, workflow_id, run.version)
        if run.actor_id != auth[0].id:
            require_google(auth[0])
        if error := await execution_restriction(
            db,
            auth[0].id,
            workspace_id,
            workflow_id,
            Graph.model_validate(version.definition),
            run.trigger,
            run.mode,
        ):
            raise HTTPException(403, error)
    try:
        await command(db, run, data.action)
    except WorkflowError as exc:
        raise HTTPException(409, str(exc)) from exc
    activity(db, workspace_id, access.actor_id, "execution." + data.action.lower(), run.id)
    await db.commit()
    return run_view(run)
