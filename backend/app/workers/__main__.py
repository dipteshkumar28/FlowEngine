import asyncio
import logging
import socket
from datetime import timedelta
from uuid import UUID, uuid4

from redis.exceptions import RedisError
from sqlalchemy.dialects.postgresql import insert

from app.core.redis import redis
from app.db.session import Session, engine
from app.email.gmail_delivery import GmailRuntime
from app.engine.orchestrator import db_now
from app.integrations.http_runtime import HttpRuntime
from app.integrations.resource_runtime import ResourceRuntime
from app.models.distributed import WorkerHeartbeat
from app.monitoring.metrics import worker_pulses
from app.nodes.registry import execute
from app.queue.config import queue_settings
from app.queue.process import pause, shutdown_event
from app.queue.streams import Streams
from app.workers.claims import claim_task, complete, renew

logger = logging.getLogger("flowengine.worker")


async def heartbeat(worker_id, config, stop, *, exiting=False):
    while not stop.is_set() or exiting:
        try:
            async with Session.begin() as db:
                now = await db_now(db)
                expiry = now if exiting else now + timedelta(seconds=config.heartbeat_expiration)
                params = dict(
                    label=socket.gethostname()[:100],
                    expires_at=expiry,
                    stopped_at=now if exiting else None,
                )
                await db.execute(
                    insert(WorkerHeartbeat)
                    .values(id=worker_id, **params)
                    .on_conflict_do_update(index_elements=[WorkerHeartbeat.id], set_=params)
                )
        except Exception:
            logger.exception("heartbeat_failed")
        if exiting:
            return
        await pause(stop, config.heartbeat_seconds)


async def process(streams, owner, message_id, fields, config):
    fields = {
        (key.decode() if isinstance(key, bytes) else key): (
            value.decode() if isinstance(value, bytes) else value
        )
        for key, value in fields.items()
    }
    try:
        execution_id, node_id, generation = (
            UUID(fields["execution"]),
            fields["node"],
            int(fields["generation"]),
        )
    except (KeyError, ValueError):
        logger.error("invalid_task_message")
        return
    disposition, lease = await claim_task(execution_id, node_id, generation, owner, config)
    if disposition == "ACK":
        await streams.acknowledge(message_id)
    if not lease:
        return
    node = lease.node.model_copy(
        update={"settings": lease.node.settings.model_copy(update={"retries": 0})}
    )
    http = HttpRuntime(node, lease.mode, lease.workflow_id, lease.actor_id, lease.execution_id)
    operation = asyncio.create_task(
        execute(
            node,
            lease.input,
            lease.inputs,
            lease.variables,
            classify=True,
            http=http,
            gmail=GmailRuntime(node.id, lease.mode, lease.actor_id, lease.execution_id),
            resource=ResourceRuntime(
                node, lease.mode, lease.workflow_id, lease.actor_id, lease.execution_id
            ),
        )
    )
    try:
        next_renewal = 0
        clock = asyncio.get_running_loop().time
        while True:
            done, _ = await asyncio.wait({operation}, timeout=min(1, config.heartbeat_seconds))
            if done:
                outputs, logs, _, error, classification = operation.result()
                if await complete(lease, outputs, logs, error, classification):
                    await streams.acknowledge(message_id)
                return
            if clock() >= next_renewal:
                status = await renew(lease, config)
                next_renewal = clock() + config.heartbeat_seconds
                if status == "CANCEL":
                    operation.cancel()
                    if await complete(
                        lease, error="Execution cancelled", classification="CANCELLED"
                    ):
                        await streams.acknowledge(message_id)
                    return
                if status == "LOST":
                    return
    finally:
        operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)


async def serve():
    config, stop = queue_settings(), shutdown_event()
    owner, streams = uuid4(), Streams()
    consumer = str(owner)
    heartbeat_stop = asyncio.Event()
    pulse = asyncio.create_task(heartbeat(owner, config, heartbeat_stop))
    metrics = asyncio.create_task(worker_pulses(stop))
    active = set()
    cursor = "0-0"
    next_claim = 0
    clock = asyncio.get_running_loop().time
    try:
        while not stop.is_set():
            done = {job for job in active if job.done()}
            for result in await asyncio.gather(*done, return_exceptions=True):
                if isinstance(result, Exception):
                    logger.error("task_delivery_failed %s", type(result).__name__)
            active -= done
            slots = config.worker_concurrency - len(active)
            if not slots:
                await pause(stop, 0.1)
                continue
            try:
                await streams.ensure_group()
                messages = []
                if clock() >= next_claim:
                    if (await streams.pending())["pending"]:
                        cursor, messages = await streams.reclaim(
                            consumer, cursor, slots, config.task_lease_seconds * 1000
                        )
                    next_claim = clock() + 2
                if not messages:
                    messages = await streams.read(consumer, slots)
                for message_id, fields in messages:
                    active.add(
                        asyncio.create_task(process(streams, owner, message_id, fields, config))
                    )
            except RedisError:
                logger.warning("task_stream_unavailable")
                await pause(stop, 1)
    finally:
        if active:
            _, unfinished = await asyncio.wait(active, timeout=config.shutdown_grace)
            for job in unfinished:
                job.cancel()
            await asyncio.gather(*active, return_exceptions=True)
        heartbeat_stop.set()
        metrics.cancel()
        await asyncio.gather(metrics, return_exceptions=True)
        await pulse
        await heartbeat(owner, config, heartbeat_stop, exiting=True)
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(serve())
