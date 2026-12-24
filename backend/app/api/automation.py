import asyncio
import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime
from uuid import UUID

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from app.api.editor import FLOW, execution_of, version_of, workflow_access
from app.core.config import settings
from app.core.redis import limit
from app.core.security import random_token, require_csrf
from app.db.session import Session
from app.engine.durable import child_version
from app.engine.graph import compile_graph
from app.engine.orchestrator import db_now, enqueue, record, redrive
from app.engine.runner import choose_roots
from app.engine.states import RUN_TERMINAL
from app.engine.values import WorkflowError, bounded, field
from app.integrations.triggers import provider_allowed
from app.models.automation import Schedule, ScheduleOccurrence, Webhook, WebhookDelivery
from app.models.distributed import ExecutionEvent, TaskAttempt, WorkflowSignal, WorkflowWait
from app.models.execution import Execution, TaskResult
from app.models.workspace import Workflow
from app.scheduler.calendar import next_occurrence, preview
from app.schemas.automation import Redrive, RuntimeUpdate, ScheduleData, SignalData, WebhookData
from app.schemas.flows import Graph
from app.services.accounts import DB, Auth, require_google
from app.services.publication import production_version

router = APIRouter(tags=["automation"])
write = [Depends(require_csrf)]
cipher = Fernet(
    base64.urlsafe_b64encode(
        hashlib.sha256(
            ("flowengine:webhook:v1:" + settings.jwt_secret.get_secret_value()).encode()
        ).digest()
    )
)


def details(item, fields):
    return {name: getattr(item, name) for name in fields}


def schedule_view(item):
    return {
        "id": item.id,
        **item.definition,
        "enabled": item.enabled,
        "next_at": item.next_at,
        "last_error": item.last_error,
    }


def hook_view(item):
    return {
        "id": item.id,
        **item.definition,
        "test_path": f"/api/v1/hooks/test/{item.id}",
        "production_path": f"/api/v1/hooks/production/{item.id}",
    }


async def scoped(db, model, identifier, workflow_id, *, lock=False):
    query = select(model).where(model.id == identifier, model.workflow_id == workflow_id)
    item = await db.scalar(query.with_for_update() if lock else query)
    if item is None:
        raise HTTPException(404, "Automation configuration is unavailable")
    return item


async def manager(db, auth, workspace_id, workflow_id, action):
    require_google(auth[0])
    access = await workflow_access(db, auth, workspace_id, workflow_id, action, edit=True)
    if access.role not in {"OWNER", "ADMIN"}:
        raise HTTPException(403, "Workspace Owner or Admin access is required")
    return access


async def event_definition(db, workflow_id, data):
    version = await version_of(db, workflow_id, data.version)
    choose_roots(
        compile_graph(Graph.model_validate(version.definition)), "EVENT", data.trigger_node
    )


@router.post(FLOW + "/schedules/preview", dependencies=write)
async def schedule_preview(
    workspace_id: UUID, workflow_id: UUID, data: ScheduleData, db: DB, auth: Auth
):
    await workflow_access(db, auth, workspace_id, workflow_id, "schedule.preview", edit=True)
    return {"occurrences": preview(data, await db_now(db))}


@router.get(FLOW + "/schedules")
async def schedules(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    await manager(db, auth, workspace_id, workflow_id, "schedule.list")
    rows = await db.scalars(
        select(Schedule)
        .where(Schedule.workflow_id == workflow_id)
        .order_by(Schedule.created_at.desc())
        .limit(100)
    )
    return [schedule_view(row) for row in rows]


async def save_schedule(db, item, workspace_id, workflow_id, data, actor_id):
    if data.enabled and not provider_allowed(data.provider, workspace_id):
        raise HTTPException(403, "This workspace has no access to the managed trigger source")
    await event_definition(db, workflow_id, data)
    bounded(data.input)
    bounded(data.provider_config)
    values = data.model_dump(mode="json")
    before = item.definition or {}
    if (before.get("provider"), before.get("provider_config")) != (
        data.provider,
        data.provider_config,
    ):
        item.checkpoint = {}
    item.definition, item.enabled, item.actor_id, item.version = (
        values,
        data.enabled,
        actor_id,
        data.version,
    )
    item.next_at = next_occurrence(data, await db_now(db))
    if item.enabled and item.next_at is None:
        raise WorkflowError("Choose a schedule with a future occurrence")
    db.add(item)
    await db.commit()
    return schedule_view(item)


@router.post(FLOW + "/schedules", dependencies=write, status_code=201)
async def create_schedule(
    workspace_id: UUID, workflow_id: UUID, data: ScheduleData, db: DB, auth: Auth
):
    access = await manager(db, auth, workspace_id, workflow_id, "schedule.create")
    return await save_schedule(
        db, Schedule(workflow_id=workflow_id), workspace_id, workflow_id, data, access.actor_id
    )


@router.put(FLOW + "/schedules/{schedule_id}", dependencies=write)
async def edit_schedule(
    workspace_id: UUID, workflow_id: UUID, schedule_id: UUID, data: ScheduleData, db: DB, auth: Auth
):
    access = await manager(db, auth, workspace_id, workflow_id, "schedule.edit")
    item = await scoped(db, Schedule, schedule_id, workflow_id, lock=True)
    return await save_schedule(db, item, workspace_id, workflow_id, data, access.actor_id)


@router.get(FLOW + "/schedules/{schedule_id}/history")
async def schedule_history(
    workspace_id: UUID, workflow_id: UUID, schedule_id: UUID, db: DB, auth: Auth
):
    await manager(db, auth, workspace_id, workflow_id, "schedule.history")
    await scoped(db, Schedule, schedule_id, workflow_id)
    rows = await db.scalars(
        select(ScheduleOccurrence)
        .where(ScheduleOccurrence.schedule_id == schedule_id)
        .order_by(ScheduleOccurrence.scheduled_at.desc())
        .limit(50)
    )
    return [details(row, ("scheduled_at", "execution_id", "status")) for row in rows]


@router.get(FLOW + "/webhooks")
async def webhooks(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    await manager(db, auth, workspace_id, workflow_id, "webhook.list")
    rows = await db.scalars(
        select(Webhook)
        .where(Webhook.workflow_id == workflow_id)
        .order_by(Webhook.created_at.desc())
        .limit(100)
    )
    return [hook_view(row) for row in rows]


def rotate_secrets(item):
    secrets = {mode: random_token() for mode in ("test", "production")}
    item.encrypted_secret = cipher.encrypt(json.dumps(secrets).encode()).decode()
    return secrets


@router.post(FLOW + "/webhooks", dependencies=write, status_code=201)
async def create_webhook(
    workspace_id: UUID, workflow_id: UUID, data: WebhookData, db: DB, auth: Auth
):
    access = await manager(db, auth, workspace_id, workflow_id, "webhook.create")
    await event_definition(db, workflow_id, data)
    item = Webhook(
        workflow_id=workflow_id,
        actor_id=access.actor_id,
        version=data.version,
        definition=data.model_dump(mode="json"),
    )
    secrets = rotate_secrets(item)
    db.add(item)
    await db.commit()
    return {**hook_view(item), "secrets": secrets}


@router.put(FLOW + "/webhooks/{hook_id}", dependencies=write)
async def edit_webhook(
    workspace_id: UUID, workflow_id: UUID, hook_id: UUID, data: WebhookData, db: DB, auth: Auth
):
    access = await manager(db, auth, workspace_id, workflow_id, "webhook.edit")
    await event_definition(db, workflow_id, data)
    item = await scoped(db, Webhook, hook_id, workflow_id, lock=True)
    item.definition, item.version, item.actor_id = (
        data.model_dump(mode="json"),
        data.version,
        access.actor_id,
    )
    await db.commit()
    return hook_view(item)


@router.post(FLOW + "/webhooks/{hook_id}/rotate", dependencies=write)
async def rotate_webhook(workspace_id: UUID, workflow_id: UUID, hook_id: UUID, db: DB, auth: Auth):
    await manager(db, auth, workspace_id, workflow_id, "webhook.rotate")
    item = await scoped(db, Webhook, hook_id, workflow_id, lock=True)
    secrets = rotate_secrets(item)
    await db.commit()
    return {**hook_view(item), "secrets": secrets}


async def read_hook_body(request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 240_000:
            raise HTTPException(413, "Webhook payload exceeds the size limit")
        data.extend(chunk)
    return bytes(data)


def verify_hook(request, config, secret, raw, now):
    headers = request.headers
    delivery = headers.get(
        "x-github-delivery" if config.auth == "GITHUB" else "idempotency-key", ""
    )
    if (
        not 1 <= len(delivery) <= 128
        or not delivery.isascii()
        or any(not 33 <= ord(char) <= 126 for char in delivery)
    ):
        raise HTTPException(400, "Provide a valid delivery identifier")
    if config.auth == "BEARER":
        expected, actual = b"Bearer " + secret, headers.get("authorization", "").encode()
    elif config.auth == "GITHUB":
        expected = b"sha256=" + hmac.new(secret, raw, "sha256").hexdigest().encode()
        actual = headers.get("x-hub-signature-256", "").encode()
    else:
        stamp = headers.get("x-flowengine-timestamp", "")
        if (
            len(stamp) > 12
            or not stamp.isascii()
            or not stamp.isdecimal()
            or abs(now.timestamp() - int(stamp)) > 300
        ):
            raise HTTPException(401, "Invalid or expired webhook signature")
        signed = stamp.encode() + b"." + delivery.encode() + b"." + raw
        expected = b"sha256=" + hmac.new(secret, signed, "sha256").hexdigest().encode()
        actual = headers.get("x-flowengine-signature", "").encode()
    if not hmac.compare_digest(expected, actual):
        raise HTTPException(401, "Invalid webhook authentication")
    return hashlib.sha256(delivery.encode()).hexdigest()


async def synchronous_response(run_id, node_ids, seconds):
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        async with Session() as db:
            run = await db.get(Execution, run_id)
            task = await db.scalar(
                select(TaskResult)
                .where(
                    TaskResult.execution_id == run_id,
                    TaskResult.node_id.in_(node_ids),
                    TaskResult.status == "SUCCEEDED",
                )
                .order_by(TaskResult.finished_at, TaskResult.node_id)
                .limit(1)
            )
            if task:
                data = task.outputs["main"]
                if data["status"] in {204, 205, 304}:
                    return Response(status_code=data["status"])
                return JSONResponse(data["body"], status_code=data["status"])
            if run.status in RUN_TERMINAL:
                break
        await asyncio.sleep(0.15)
    return JSONResponse({"execution_id": str(run_id), "status": "ACCEPTED"}, status_code=202)


@router.post("/hooks/{mode}/{hook_id}")
async def receive_hook(mode: str, hook_id: UUID, request: Request, db: DB):
    if mode not in {"test", "production"}:
        raise HTTPException(404, "Webhook is unavailable")
    await limit(request, "webhook-source", 60)
    await limit(request, "webhook", 120, identity=str(hook_id))
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415, "Send an application/json payload")
    raw = await read_hook_body(request)
    hook = await db.get(Webhook, hook_id, with_for_update=True)
    if not hook:
        raise HTTPException(404, "Webhook is unavailable")
    config = WebhookData.model_validate(hook.definition)
    secret = json.loads(cipher.decrypt(hook.encrypted_secret.encode()))[mode].encode()
    key = verify_hook(request, config, secret, raw, datetime.now(UTC))
    fingerprint = hashlib.sha256(raw).hexdigest()
    body_key = fingerprint if config.auth in {"GITHUB", "BEARER"} else key
    existing = await db.scalar(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.webhook_id == hook.id,
            WebhookDelivery.mode == mode,
            (WebhookDelivery.key == key) | (WebhookDelivery.body_key == body_key),
        )
        .order_by(WebhookDelivery.key)
        .limit(1)
    )
    if existing:
        if existing.fingerprint != fingerprint:
            raise HTTPException(409, "Webhook delivery conflicts with an earlier request")
        return JSONResponse(
            {"execution_id": str(existing.execution_id), "status": "DUPLICATE"}, status_code=202
        )
    if not hook.definition[mode]:
        raise HTTPException(404, "Webhook is unavailable")
    try:
        data = bounded(json.loads(raw))
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Webhook needs bounded JSON") from exc
    if not isinstance(data, dict) or any(
        field(data, key) is None for key in config.required_fields
    ):
        raise HTTPException(422, "Webhook needs an object with all required fields")
    workflow = await db.get(Workflow, hook.workflow_id)
    context = Execution(workspace_id=workflow.workspace_id, actor_id=hook.actor_id)
    latest = await child_version(db, context, str(workflow.id))
    version = (
        latest if config.version is None else await version_of(db, workflow.id, config.version)
    )
    if mode == "production":
        version = await production_version(db, workflow.id, config.version)
    graph = Graph.model_validate(version.definition)
    run = await enqueue(
        db,
        version,
        graph,
        hook.actor_id,
        "EVENT",
        config.trigger_node,
        data,
        key=f"webhook:{hook.id}:{mode}:{key}",
        mode="PRODUCTION" if mode == "production" else "TEST",
    )
    db.add(
        WebhookDelivery(
            webhook_id=hook.id,
            mode=mode,
            key=key,
            body_key=body_key,
            fingerprint=fingerprint,
            execution_id=run.id,
        )
    )
    if mode == "test":
        hook.definition = {**hook.definition, "test": False}
    await db.commit()
    nodes = [node.id for node in graph.nodes if node.type == "webhook-response"]
    if config.response_seconds and nodes:
        return await synchronous_response(run.id, nodes, config.response_seconds)
    return JSONResponse({"execution_id": str(run.id), "status": "ACCEPTED"}, status_code=202)


@router.get(FLOW + "/executions/{execution_id}/runtime")
async def runtime_status(
    workspace_id: UUID, workflow_id: UUID, execution_id: UUID, db: DB, auth: Auth
):
    await workflow_access(db, auth, workspace_id, workflow_id, "runtime.query")
    run = await execution_of(db, workflow_id, execution_id)
    waits = await db.scalars(select(WorkflowWait).where(WorkflowWait.execution_id == run.id))
    attempts = await db.scalars(
        select(TaskAttempt)
        .where(TaskAttempt.execution_id == run.id)
        .order_by(TaskAttempt.started_at.desc())
        .limit(300)
    )
    events = await db.scalars(
        select(ExecutionEvent)
        .where(ExecutionEvent.execution_id == run.id)
        .order_by(ExecutionEvent.created_at.desc())
        .limit(100)
    )
    children = await db.scalars(
        select(Execution)
        .where(Execution.parent_id == run.id, Execution.workflow_id == run.workflow_id)
        .order_by(Execution.created_at.desc())
        .limit(100)
    )
    return {
        "revision": run.revision,
        "variables": run.runtime,
        "continuation": run.continuation,
        "waits": [
            details(item, ("node_id", "kind", "status", "due_at", "parameters")) for item in waits
        ],
        "attempts": [
            details(
                item,
                (
                    "node_id",
                    "fence",
                    "state",
                    "classification",
                    "error",
                    "started_at",
                    "finished_at",
                ),
            )
            for item in attempts
        ],
        "events": [
            details(item, ("id", "node_id", "kind", "data", "created_at")) for item in events
        ],
        "children": [
            details(item, ("id", "workflow_id", "status", "version", "trigger"))
            for item in children
        ],
    }


@router.post(FLOW + "/executions/{execution_id}/signals", dependencies=write)
async def send_signal(
    workspace_id: UUID, workflow_id: UUID, execution_id: UUID, data: SignalData, db: DB, auth: Auth
):
    require_google(auth[0])
    access = await workflow_access(db, auth, workspace_id, workflow_id, "runtime.signal", edit=True)
    run = await execution_of(db, workflow_id, execution_id, lock=True)
    value = bounded(data.data)
    rows = await db.scalars(select(WorkflowWait).where(WorkflowWait.execution_id == run.id))
    matches = [item for item in rows if item.parameters.get("signal") == data.name]
    if any(item.kind == "approval" for item in matches):
        if access.role not in {"OWNER", "ADMIN"}:
            raise HTTPException(403, "Workspace Owner or Admin approval is required")
        if not isinstance(value, dict) or type(value.get("approved")) is not bool:
            raise HTTPException(422, "An approval signal requires an approved boolean")
    key = hashlib.sha256(data.key.encode()).hexdigest()
    previous = await db.scalar(
        select(WorkflowSignal).where(
            WorkflowSignal.execution_id == run.id,
            WorkflowSignal.key == key,
        )
    )
    if previous:
        if previous.name != data.name or previous.data != value:
            raise HTTPException(409, "Signal key already exists with different data")
        return {"status": "DUPLICATE"}
    if run.status in RUN_TERMINAL or run.status == "CANCELLING":
        raise HTTPException(409, "Execution already ended")
    active = [item for item in matches if item.status == "WAITING"]
    if not active:
        raise HTTPException(409, "No active wait accepts this signal")
    db.add(WorkflowSignal(execution_id=run.id, name=data.name, key=key, data=value))
    now = await db_now(db)
    for item in active:
        item.due_at = now
    record(db, run, "signal.received", signal_name=data.name)
    await db.commit()
    return {"status": "RECEIVED"}


@router.put(FLOW + "/executions/{execution_id}/runtime", dependencies=write)
async def update_runtime(
    workspace_id: UUID,
    workflow_id: UUID,
    execution_id: UUID,
    data: RuntimeUpdate,
    db: DB,
    auth: Auth,
):
    require_google(auth[0])
    await workflow_access(db, auth, workspace_id, workflow_id, "runtime.update", edit=True)
    run = await execution_of(db, workflow_id, execution_id, lock=True)
    if run.status in RUN_TERMINAL or run.revision != data.revision or run.status == "CANCELLING":
        raise HTTPException(409, "Execution revision changed or the execution ended")
    run.runtime, run.revision = bounded(data.variables), run.revision + 1
    record(db, run, "runtime.updated", revision=run.revision)
    await db.commit()
    return {"revision": run.revision, "variables": run.runtime}


@router.post(FLOW + "/executions/{execution_id}/redrive", dependencies=write)
async def redrive_task(
    workspace_id: UUID, workflow_id: UUID, execution_id: UUID, data: Redrive, db: DB, auth: Auth
):
    await manager(db, auth, workspace_id, workflow_id, "execution.redrive")
    run = await execution_of(db, workflow_id, execution_id, lock=True)
    try:
        await redrive(db, run, data.node_id, confirm_side_effect=data.confirm_side_effect)
    except WorkflowError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"status": run.status}
