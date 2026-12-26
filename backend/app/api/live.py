import asyncio
import hashlib
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError
from sqlalchemy import func, select

from app.api.editor import execution_of, run_view, workflow_access
from app.core.config import settings
from app.core.redis import redis
from app.db.session import Session
from app.engine.runner import run_tasks
from app.models.distributed import ExecutionEvent
from app.models.monitoring import Notification
from app.services.accounts import device_auth
from app.websocket.events import topic

router = APIRouter(tags=["live"])


async def execution_summary(workspace_id, workflow_id, execution_id, websocket):
    async with Session() as db:
        auth = await device_auth(websocket, db)
        await workflow_access(db, auth, workspace_id, workflow_id, "execution.subscribe")
        run = await execution_of(db, workflow_id, execution_id)
        tasks = await run_tasks(db, execution_id)
        event_id = await db.scalar(
            select(ExecutionEvent.id)
            .where(ExecutionEvent.execution_id == execution_id)
            .order_by(ExecutionEvent.created_at.desc(), ExecutionEvent.id.desc())
            .limit(1)
        )
        return {
            **run_view(run),
            "revision": run.revision,
            "activity": event_id,
            "tasks": [
                {
                    "id": key,
                    "status": task.status,
                    "attempts": task.attempts,
                    "finished_at": task.finished_at,
                }
                for key, task in sorted(tasks.items())
            ],
        }


async def stream(websocket, channel, snapshot):
    if websocket.headers.get("origin") != settings.frontend_origin:
        await websocket.close(4403)
        return
    try:
        await snapshot()
    except HTTPException as exc:
        await websocket.close(4401 if exc.status_code == 401 else 4403)
        return
    await websocket.accept()
    last = None
    task = asyncio.create_task(websocket.receive())
    try:
        async with redis.pubsub(ignore_subscribe_messages=True) as subscription:
            await subscription.subscribe(channel)
            while True:
                # Authorization and committed state are rechecked for every send and after inactivity.
                data = jsonable_encoder(await snapshot())
                digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                if last != digest:
                    try:
                        await asyncio.wait_for(
                            websocket.send_json({"type": "snapshot", "id": digest, "data": data}), 5
                        )
                    except RuntimeError:
                        # ASGI can close the transport before the receive task sees the disconnect.
                        return
                    last = digest
                poll = asyncio.create_task(subscription.get_message(timeout=5))
                try:
                    await asyncio.wait({task, poll}, return_when=asyncio.FIRST_COMPLETED)
                    if task.done():
                        packet = task.result()
                        if packet["type"] == "websocket.disconnect":
                            return
                        await websocket.close(1008)
                        return
                    poll.result()
                finally:
                    if not poll.done():
                        poll.cancel()
                        await asyncio.gather(poll, return_exceptions=True)
                await asyncio.sleep(0.08)
    except HTTPException as exc:
        if not task.done():
            try:
                await websocket.close(4401 if exc.status_code == 401 else 4403)
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass
    except (WebSocketDisconnect, RedisError, TimeoutError, OSError):
        if not task.done():
            try:
                await websocket.close(1013)
            except (RuntimeError, OSError):
                pass
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.websocket(
    "/live/workspaces/{workspace_id}/workflows/{workflow_id}/executions/{execution_id}"
)
async def watch_execution(
    websocket: WebSocket, workspace_id: UUID, workflow_id: UUID, execution_id: UUID
):
    await stream(
        websocket,
        topic("execution", execution_id),
        lambda: execution_summary(workspace_id, workflow_id, execution_id, websocket),
    )


@router.websocket("/live/inbox")
async def watch_inbox(websocket: WebSocket):
    if websocket.headers.get("origin") != settings.frontend_origin:
        await websocket.close(4403)
        return
    try:
        async with Session() as db:
            user, _ = await device_auth(websocket, db)
            user_id = user.id
    except HTTPException:
        await websocket.close(4401)
        return

    async def snapshot():
        async with Session() as db:
            user, _ = await device_auth(websocket, db)
            if user.id != user_id:
                raise HTTPException(403, "Subscription changed")
            count, latest = (
                await db.execute(
                    select(
                        func.count().filter(Notification.read_at.is_(None)),
                        func.max(Notification.created_at),
                    ).where(Notification.user_id == user_id, Notification.visible.is_(True))
                )
            ).one()
            return {"unread": count, "latest": latest}

    await stream(websocket, topic("inbox", user_id), snapshot)
