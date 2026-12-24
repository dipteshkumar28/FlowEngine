import asyncio
import hashlib
import hmac
import json
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, update
from test_accounts import API, browser, write
from test_engine import detail, graph, node, setup, start

from app.db.session import Session
from app.engine.orchestrator import db_now
from app.engine.values import RetryableWorkflowError
from app.models.distributed import TaskAttempt, TaskMessage, WorkerHeartbeat
from app.models.execution import Execution, TaskResult
from app.nodes.registry import REGISTRY
from app.outbox.__main__ import dispatch
from app.queue.config import QueueSettings
from app.queue.streams import Streams
from app.recovery.__main__ import reconcile
from app.scheduler.__main__ import tick
from app.scheduler.calendar import next_occurrence
from app.schemas.automation import ScheduleData
from app.workers.__main__ import process
from app.workers.claims import claim_task, complete

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def new_worker(expires=None):
    worker = uuid4()
    async with Session.begin() as db:
        db.add(
            WorkerHeartbeat(
                id=worker,
                label="integration",
                expires_at=expires or await db_now(db) + timedelta(minutes=2),
            )
        )
    return worker


async def poll(streams, run_id, worker, config=None):
    config = config or QueueSettings()
    await dispatch(streams, execution_id=run_id)
    messages = await streams.read(str(worker), 20)
    for identifier, data in messages:
        await process(streams, worker, identifier, data, config)
    return len(messages)


async def test_duplicate_delivery_reclaim_and_workspace_capacity():
    config = QueueSettings(workspace_concurrency=1)
    streams = Streams(namespace=f"flowengine:test:{uuid4()}")
    definition = graph(
        [node("left", "manual"), node("right", "manual"), node("join", "merge", mode="join")],
        [("left", "join", "main"), ("right", "join", "main")],
    )
    async with browser() as client:
        path, _ = await setup(client, definition)
        run_id = await start(client, path, 5)
        first, second = await new_worker(), await new_worker()
        assert await dispatch(streams, execution_id=run_id) == 2
        async with Session() as db:
            recorded = await db.scalar(
                select(TaskMessage).where(
                    TaskMessage.execution_id == run_id, TaskMessage.node_id == "left"
                )
            )
            await streams.publish(recorded)
        assert len(await streams.read(str(first), 20)) == 3
        assert (await streams.pending())["pending"] == 3
        _, reclaimed = await streams.reclaim(str(second), "0-0", 20, 0)
        assert len(reclaimed) == 3
        results = await asyncio.gather(
            claim_task(run_id, "left", 1, first, config),
            claim_task(run_id, "right", 1, second, config),
        )
        leases = [lease for _, lease in results if lease]
        assert len(leases) == 1
        lease = leases[0]
        assert await complete(lease, {"main": 5})
        assert not await complete(lease, {"main": 99})
        for message_id, data in reclaimed:
            await process(streams, second, message_id, data, config)
        assert (await streams.pending())["pending"] == 0
        await asyncio.sleep(1.55)
        await poll(streams, run_id, second, config)
        await poll(streams, run_id, second, config)
        result = await detail(client, path, run_id)
        assert result["status"] == "SUCCEEDED"
        assert result["tasks"][-1]["outputs"] == {"main": [5, 5]}
        assert result["tasks"][-1]["attempts"] == 1


async def test_expired_lease_fences_worker_and_redis_reconciliation():
    streams = Streams(namespace=f"flowengine:test:{uuid4()}")
    replacement_stream = Streams(namespace=f"flowengine:restart:{uuid4()}")
    definition = graph([node("start", "manual"), node("next", "noop")], [("start", "next", "main")])
    async with browser() as client:
        path, _ = await setup(client, definition)
        run_id = await start(client, path, {"marker": True})
        first, second = await new_worker(), await new_worker()
        await dispatch(streams, execution_id=run_id)
        _, old = await claim_task(run_id, "start", 1, first)
        async with Session.begin() as db:
            now = await db_now(db)
            await db.execute(
                update(WorkerHeartbeat)
                .where(WorkerHeartbeat.id == first)
                .values(expires_at=now - timedelta(seconds=1))
            )
            await db.execute(
                update(TaskResult)
                .where(TaskResult.execution_id == run_id, TaskResult.node_id == "start")
                .values(task_lease_until=now - timedelta(seconds=1))
            )
        await reconcile(execution_id=run_id)
        assert not await complete(old, {"main": "stale"})
        await asyncio.sleep(2.55)
        await dispatch(streams, execution_id=run_id)
        # An older delivery may still be queued, or Redis may have lost its stream.
        async with Session.begin() as db:
            earlier = await db_now(db) - timedelta(seconds=5)
            await db.execute(
                update(TaskResult)
                .where(TaskResult.execution_id == run_id, TaskResult.node_id == "start")
                .values(dispatched_at=earlier)
            )
            await db.execute(
                update(TaskMessage)
                .where(TaskMessage.execution_id == run_id, TaskMessage.published_at.is_not(None))
                .values(published_at=earlier)
            )
        config = QueueSettings(reconcile_seconds=1)
        await reconcile(config, execution_id=run_id, streams=streams)
        assert await dispatch(streams, execution_id=run_id) == 0
        await asyncio.sleep(1.1)
        await reconcile(config, execution_id=run_id, streams=replacement_stream)
        assert await poll(replacement_stream, run_id, second) == 1
        assert await poll(replacement_stream, run_id, second) == 1
        result = await detail(client, path, run_id)
        assert result["status"] == "SUCCEEDED"
        assert result["tasks"][-1]["outputs"] == {"main": {"marker": True}}
        async with Session() as db:
            history = await db.scalars(
                select(TaskAttempt)
                .where(TaskAttempt.execution_id == run_id, TaskAttempt.node_id == "start")
                .order_by(TaskAttempt.fence)
            )
            assert [attempt.state for attempt in history] == ["EXPIRED", "SUCCEEDED"]


async def test_retry_schedules_dead_letters_and_owner_redrive(monkeypatch):
    state = {"count": 0, "fail": True}

    def faulty(ctx, _):
        state["count"] += 1
        if state["fail"]:
            raise RetryableWorkflowError("Provider temporarily unavailable")
        return ctx.input

    monkeypatch.setitem(REGISTRY, ("noop", 1), replace(REGISTRY["noop", 1], executor=faulty))
    step = node("work", "noop")
    step["settings"] = {"retries": 1}
    streams = Streams(namespace=f"flowengine:test:{uuid4()}")
    async with browser() as client:
        path, _ = await setup(client, graph([step]))
        run_id = await start(client, path, "sample")
        worker = await new_worker()
        assert await poll(streams, run_id, worker) == 1
        async with Session() as db:
            task = await db.get(TaskResult, (run_id, "work"))
            assert task.status == "PENDING" and task.retry_count == 1
            assert task.available_at > await db_now(db)
        await asyncio.sleep(2.55)
        assert await poll(streams, run_id, worker) == 1
        assert (await detail(client, path, run_id))["status"] == "FAILED"
        await dispatch(streams, execution_id=run_id)
        assert await streams.redis.xlen(streams.dead_letters) == 1
        state["fail"] = False
        response = await write(
            client, "POST", f"{path}/executions/{run_id}/redrive", json={"node_id": "work"}
        )
        assert response.status_code == 200, response.text
        assert await poll(streams, run_id, worker) == 1
        assert (await detail(client, path, run_id))["status"] == "SUCCEEDED"
        assert state["count"] == 3


async def test_durable_delay_approval_signals_and_revision():
    streams = Streams(namespace=f"flowengine:test:{uuid4()}")
    definition = graph(
        [
            node("start", "manual"),
            node("delay", "delay", seconds=1),
            node("approve", "approval"),
            node("done", "math", expression='input + vars["add"]'),
        ],
        [("start", "delay", "main"), ("delay", "approve", "main"), ("approve", "done", "main")],
    )
    async with browser() as client:
        path, _ = await setup(client, definition)
        run_id = await start(client, path, 4)
        worker = await new_worker()
        assert await poll(streams, run_id, worker) == 1
        wait_path = f"{path}/executions/{run_id}"
        parked = await detail(client, path, run_id)
        assert parked["status"] == "WAITING"
        assert [task["status"] for task in parked["tasks"]] == [
            "SUCCEEDED",
            "WAITING",
            "PENDING",
            "PENDING",
        ]
        assert await dispatch(streams, execution_id=run_id) == 0
        await asyncio.sleep(1.1)
        await reconcile(execution_id=run_id)
        assert (await detail(client, path, run_id))["tasks"][2]["status"] == "WAITING"
        updated = await write(
            client, "PUT", wait_path + "/runtime", json={"revision": 0, "variables": {"add": 7}}
        )
        assert updated.json()["revision"] == 1
        signal = {"name": "approval", "key": "approved-1", "data": {"approved": True}}
        assert (await write(client, "POST", wait_path + "/signals", json=signal)).json()[
            "status"
        ] == "RECEIVED"
        assert (await write(client, "POST", wait_path + "/signals", json=signal)).json()[
            "status"
        ] == "DUPLICATE"
        await reconcile(execution_id=run_id)
        assert await poll(streams, run_id, worker) == 1
        assert (await detail(client, path, run_id))["tasks"][-1]["outputs"] == {"main": 11}


async def test_schedule_duplication_and_timezone(monkeypatch):
    local = ScheduleData(
        name="Local", mode="ONCE", timezone="Asia/Kolkata", starts_at="2026-12-14T09:00"
    )
    assert local.starts_at == datetime(2026, 12, 14, 3, 30, tzinfo=UTC)
    with pytest.raises(ValidationError, match="valid local times"):
        ScheduleData(
            name="Gap", mode="ONCE", timezone="America/New_York", starts_at="2026-03-08T02:30"
        )
    impossible = ScheduleData(name="Impossible", mode="CRON", cron="0 9 31 2 *")
    assert next_occurrence(impossible, datetime(2026, 12, 14, tzinfo=UTC)) is None
    daily = ScheduleData(name="DST", mode="DAILY", time="02:30", timezone="America/New_York")
    assert next_occurrence(daily, datetime(2026, 3, 8, 5, tzinfo=UTC)) == datetime(
        2026, 3, 9, 6, 30, tzinfo=UTC
    )
    async with browser() as client:
        path, _ = await setup(client, graph([node("trigger", "schedule")]))
        config = {
            "name": "Once",
            "mode": "ONCE",
            "starts_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
        }
        response = await write(client, "POST", path + "/schedules", json=config)
        assert response.status_code == 201, response.text
        schedule_id = UUID(response.json()["id"])
        await asyncio.sleep(1.1)
        assert (await asyncio.gather(tick(schedule_id), tick(schedule_id))).count(True) == 1
        history = (await client.get(f"{API}{path}/schedules/{schedule_id}/history")).json()
        assert len(history) == 1 and history[0]["execution_id"]
        managed = {"name": "File", "mode": "INTERVAL", "provider": "FILE"}
        monkeypatch.setenv("FLOWENGINE_POLL_WORKSPACES", str(uuid4()))
        denied = await write(client, "POST", path + "/schedules", json=managed)
        assert denied.status_code == 403
        monkeypatch.setenv("FLOWENGINE_POLL_WORKSPACES", path.split("/")[2])
        allowed = await write(client, "POST", path + "/schedules", json=managed)
        assert allowed.status_code == 201, allowed.text


async def test_webhook_signature_replay_and_client_idempotency():
    async with browser() as client:
        path, _ = await setup(client, graph([node("trigger", "webhook"), node("begin", "manual")]))
        hook = await write(
            client,
            "POST",
            path + "/webhooks",
            json={
                "name": "Signed",
                "test": True,
                "required_fields": ["event"],
                "trigger_node": "trigger",
            },
        )
        assert hook.status_code == 201, hook.text
        hook = hook.json()
        immutable = {"Idempotency-Key": "manual-once"}
        first = await write(
            client, "POST", path + "/executions", headers=immutable, json={"input": 5}
        )
        second = await write(
            client, "POST", path + "/executions", headers=immutable, json={"input": 5}
        )
        assert first.json()["id"] == second.json()["id"]
        assert (
            await write(client, "POST", path + "/executions", headers=immutable, json={"input": 9})
        ).status_code in {409, 422}
        stamp = str(int(datetime.now(UTC).timestamp()))
        raw = json.dumps({"event": "created"}).encode()
        key = "delivery-1"
        signature = hmac.new(
            hook["secrets"]["test"].encode(),
            b".".join((stamp.encode(), key.encode(), raw)),
            hashlib.sha256,
        ).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": key,
            "X-FlowEngine-Timestamp": stamp,
            "X-FlowEngine-Signature": "sha256=" + signature,
        }

        async def post(path, values=raw, metadata=headers):
            return await client.post(path, content=values, headers=metadata)

        assert (await post(hook["production_path"])).status_code == 401
        assert (await post(hook["test_path"], raw + b" ")).status_code == 401
        assert (
            await post(hook["test_path"], metadata={**headers, "X-FlowEngine-Timestamp": "10"})
        ).status_code == 401
        delivered, duplicate = await asyncio.gather(
            post(hook["test_path"]), post(hook["test_path"])
        )
        assert delivered.status_code == duplicate.status_code == 202
        assert delivered.json()["execution_id"] == duplicate.json()["execution_id"]
        assert {delivered.json()["status"], duplicate.json()["status"]} == {"ACCEPTED", "DUPLICATE"}


async def test_disposable_redis_restart_and_worker_process_crash():
    if os.environ.get("FLOWENGINE_PHASE4_DISPOSABLE_REDIS") != "127.0.0.1:27379":
        pytest.skip("Requires the dedicated flowengine-phase4-redis-test container on port 27379")
    redis_url = "redis://127.0.0.1:27379/0"
    connection = Redis.from_url(redis_url)
    namespace = f"flowengine:crash-test:{uuid4()}"
    streams = Streams(connection, namespace)
    worker_script = """
import asyncio
from dataclasses import replace
from app.nodes.registry import REGISTRY
from app.workers.__main__ import serve
async def slow(ctx, params):
    await asyncio.sleep(120)
    return ctx.input
REGISTRY["noop", 1] = replace(REGISTRY["noop", 1], executor=slow, asynchronous=True)
asyncio.run(serve())
"""
    environment = {
        **os.environ,
        "REDIS_URL": redis_url,
        "FLOWENGINE_QUEUE_NAMESPACE": namespace,
        "FLOWENGINE_HEARTBEAT_SECONDS": "0.3",
        "FLOWENGINE_HEARTBEAT_EXPIRATION": "3",
        "FLOWENGINE_TASK_LEASE_SECONDS": "4",
    }
    try:
        async with browser() as client:
            path, _ = await setup(client, graph([node("run", "noop")]))
            run_id = await start(client, path, {"durable": True})
            await dispatch(streams, execution_id=run_id)
            worker = await asyncio.create_subprocess_exec(
                sys.executable, "-c", worker_script, env=environment
            )
            try:
                async with asyncio.timeout(12):
                    while True:
                        async with Session() as db:
                            task = await db.get(TaskResult, (run_id, "run"))
                            if task.status == "RUNNING":
                                break
                        await asyncio.sleep(0.1)
                assert task.fence == 1
            finally:
                if worker.returncode is None:
                    worker.kill()
                await worker.wait()
            restart = await asyncio.create_subprocess_exec(
                "docker",
                "restart",
                "flowengine-phase4-redis-test",
                stdout=asyncio.subprocess.DEVNULL,
            )
            assert await restart.wait() == 0
            async with asyncio.timeout(10):
                while True:
                    try:
                        if await connection.ping():
                            break
                    except RedisError:
                        await asyncio.sleep(0.1)
            assert await connection.xlen(streams.stream) == 0
            await asyncio.sleep(3.15)
            await reconcile(execution_id=run_id)
            await asyncio.sleep(2.55)
            second = await new_worker()
            assert await poll(streams, run_id, second) == 1
            state = await detail(client, path, run_id)
            assert state["status"] == "SUCCEEDED"
            assert state["tasks"][0]["attempts"] == 2
            assert state["tasks"][0]["outputs"] == {"main": {"durable": True}}
    finally:
        await connection.aclose()


async def add_workflow(client, workspace_path, name, definition):
    result = await write(client, "POST", workspace_path + "/workflows", json={"name": name})
    assert result.status_code == 201, result.text
    flow_id = result.json()["id"]
    path = workspace_path + "/workflows/" + flow_id
    saved = await write(
        client,
        "POST",
        path + "/versions",
        json={"base_version": 1, "graph": definition.model_dump(mode="json")},
    )
    assert saved.status_code == 200, saved.text
    return path


async def test_child_workflow_and_compensation():
    from app.models.distributed import Compensation, WorkflowWait

    streams = Streams(namespace=f"flowengine:test:{uuid4()}")
    async with browser() as client:
        child_path, child_id = await setup(client, graph([node("child", "manual")]))
        root = child_path.split("/workflows/")[0]
        parent_path = await add_workflow(
            client,
            root,
            "With child",
            graph(
                [
                    node("start", "manual"),
                    node("call", "child-workflow", workflow_id=child_id),
                ],
                [("start", "call", "main")],
            ),
        )
        worker = await new_worker()
        parent_id = await start(client, parent_path, {"amount": 12})
        await poll(streams, parent_id, worker)
        assert (await detail(client, parent_path, parent_id))["status"] == "WAITING"
        async with Session.begin() as db:
            waiting = await db.get(WorkflowWait, (parent_id, "call"))
            child_run_id = waiting.child_id
            waiting.due_at = await db_now(db)
        assert await poll(streams, child_run_id, worker) == 1
        await reconcile(execution_id=parent_id)
        assert (await detail(client, parent_path, parent_id))["tasks"][-1]["outputs"]["main"][
            "outputs"
        ] == {"child": {"main": {"amount": 12}}}

        saga = await add_workflow(
            client,
            root,
            "Saga",
            graph(
                [
                    node("start", "manual"),
                    node("register", "compensate", workflow_id=child_id),
                    node("stop", "stop", fail=True),
                ],
                [("start", "register", "main"), ("register", "stop", "main")],
            ),
        )
        saga_id = await start(client, saga, {"refund": 12})
        await poll(streams, saga_id, worker)
        await poll(streams, saga_id, worker)
        assert (await detail(client, saga, saga_id))["status"] == "FAILED"
        await reconcile(execution_id=saga_id)
        async with Session() as db:
            checkpoint = await db.get(Compensation, (saga_id, "register"))
            assert checkpoint.status == "RUNNING"
        await poll(streams, checkpoint.child_id, worker)
        await reconcile(execution_id=saga_id)
        async with Session() as db:
            checkpoint = await db.get(Compensation, (saga_id, "register"))
            assert checkpoint.status == "SUCCEEDED"


async def test_continue_as_new_is_bounded():
    from app.engine.durable import MAX_CHAIN

    async with browser() as client:
        path, _ = await setup(client, graph([node("continue", "continue-as-new")]))
        run_id = await start(client, path, {"id": "next"})
        initial = await detail(client, path, run_id)
        assert initial["status"] == "SUCCEEDED"
        async with Session() as db:
            chain = list(
                await db.scalars(
                    select(Execution)
                    .where(Execution.origin_id == run_id)
                    .order_by(Execution.continuation)
                )
            )
            assert len(chain) == MAX_CHAIN
            assert chain[-1].status == "FAILED" and "chain limit" in chain[-1].error


async def test_file_provider_checkpoint(tmp_path, monkeypatch):
    from app.engine.values import WorkflowError
    from app.integrations.triggers import poll_provider

    (tmp_path / "sample.txt").write_text("local event", encoding="utf-8")
    monkeypatch.setenv("FLOWENGINE_POLL_FILE_ROOT", str(tmp_path))
    value, cursor = await poll_provider("FILE", {"path": "sample.txt"}, {})
    assert value["content"] == "local event"
    assert (await poll_provider("FILE", {"path": "sample.txt"}, cursor))[0] is None
    with pytest.raises(WorkflowError, match="configured root"):
        await poll_provider("FILE", {"path": "../sample.txt"}, {})
