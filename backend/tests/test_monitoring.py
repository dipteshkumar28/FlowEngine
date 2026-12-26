import asyncio
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_accounts import API, browser, create_account, write
from test_engine import graph, node, setup, start
from test_workspaces import decision, invite

from app.api import live
from app.db.session import Session
from app.email.notifications import deliver_pending
from app.models.account import now
from app.models.execution import Execution
from app.models.monitoring import AuditEvent, Notification

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_history_filters_export_dashboard_audit_and_scoped_inbox():
    async with browser() as owner, browser() as employee, browser() as outsider:
        route, workflow_id = await setup(owner, graph([node("start", "manual")]))
        root = route.split("/workflows/")[0]
        first = await start(owner, route, {"safe": True})
        second = await start(owner, route, {"secret": "test-data-omitted-in-export"})
        async with Session.begin() as db:
            run = await db.get(Execution, first)
            run.status = "SUCCEEDED"
            run.started_at = now() - timedelta(seconds=4)
            run.finished_at = now()
            run = await db.get(Execution, second)
            run.status = "FAILED"
            run.started_at = now() - timedelta(seconds=2)
            run.finished_at = now()

        url = f"{API}{root}/execution-history"
        listing = (await owner.get(url, params={"size": 1})).json()
        assert listing["total"] == 2 and len(listing["items"]) == 1
        second_page = (await owner.get(url, params={"size": 1, "page": 2})).json()
        assert listing["items"][0]["id"] != second_page["items"][0]["id"]
        export = await owner.get(
            url, params={"status": "FAILED", "export": "true", "search": str(second)[:8]}
        )
        assert export.status_code == 200
        assert export.headers["content-disposition"].endswith('.json"')
        assert export.json()["total"] == 1
        assert "test-data-omitted-in-export" not in export.text
        stats = (await owner.get(API + root + "/analytics")).json()
        assert stats["workflows"] == 1 and stats["executions"] == 2
        assert stats["failed"] == 1 and stats["success_rate"] == 50
        assert stats["mean_seconds"] >= 3
        audits = (await owner.get(API + root + "/audit-log")).json()
        assert any(
            item["action"] == "execution.queued"
            and re.fullmatch(r"[a-f0-9]{32}", item["correlation_id"])
            for item in audits["items"]
        )

        await create_account(outsider)
        email = await create_account(employee)
        invitation, token = await invite(owner, root, email, "WORKFLOW", targets=[workflow_id])
        proof = {"invitation_id": invitation["id"]}
        assert (
            await write(outsider, "POST", "/invitations/preview", json=proof)
        ).status_code == 404
        assert (
            await write(employee, "POST", "/invitations/preview", json=proof)
        ).status_code == 200
        assert (
            await write(
                employee, "POST", "/invitations/decision", json={**proof, "decision": "ACCEPT"}
            )
        ).status_code == 200
        assert (await decision(employee, token)).status_code == 404
        assert (await employee.get(url)).json()["total"] == 2
        assert (await employee.get(API + root + "/audit-log")).status_code == 404
        assert (await outsider.get(url, params={"export": "true"})).status_code == 404

        notices = (await employee.get(API + "/notifications")).json()
        item = next(item for item in notices["items"] if item["kind"] == "invitation")
        path = "/notifications/" + item["id"]
        assert (await write(outsider, "PATCH", path, json={"read": True})).status_code == 404
        assert (await write(employee, "PATCH", path, json={"read": True})).status_code == 200
        assert (await employee.get(API + "/notifications")).json()["unread"] == notices[
            "unread"
        ] - 1
        assert (await write(employee, "PATCH", path, json={"read": False})).status_code == 200


async def test_opt_in_failure_notification_records_disabled_email():
    async with browser() as owner:
        route, _ = await setup(owner, graph([node("start", "manual")]))
        assert (
            await write(
                owner,
                "PUT",
                "/notifications/preferences",
                json={
                    "category": "failure",
                    "in_app": False,
                    "email": True,
                },
            )
        ).status_code == 200
        run_id = await start(owner, route, None)
        async with Session.begin() as db:
            run = await db.get(Execution, run_id)
            run.status = "FAILED"
            run.finished_at = now()
        async with Session() as db:
            notice = await db.scalar(select(Notification).where(Notification.resource_id == run_id))
            assert notice.email_state == "PENDING" and not notice.visible
            identifier = notice.id
            event = await db.scalar(
                select(AuditEvent).where(AuditEvent.resource_id == run_id).limit(1)
            )
            assert event is not None
        await deliver_pending(identifier)
        async with Session() as db:
            saved = await db.get(Notification, identifier)
            assert saved.email_state == "DISABLED"
            assert saved.email_attempts == 0
        assert all(
            item["id"] != str(identifier)
            for item in (await owner.get(API + "/notifications")).json()["items"]
        )


async def test_metrics_require_operator_token_and_expose_real_gauges(monkeypatch):
    token = uuid4().hex
    monkeypatch.setenv("FLOWENGINE_METRICS_TOKEN", token)
    async with browser() as client:
        assert (await client.get("/metrics")).status_code == 401
        assert (
            await client.get("/metrics", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401
        result = await client.get("/metrics", headers={"Authorization": "Bearer " + token})
        assert result.status_code == 200
        assert 'flowengine_dependency_up{dependency="postgres"} 1.0' in result.text
        assert 'flowengine_dependency_up{dependency="redis"} 1.0' in result.text
        assert "flowengine_outbox_pending" in result.text and token not in result.text
        assert "flowengine_failed_executions_last_minute" in result.text
        assert 'flowengine_email_delivery_issues{source="transactional"}' in result.text
        assert 'flowengine_email_delivery_issues{source="invitation"}' in result.text


async def test_live_stream_cleans_up_when_transport_closes_before_receive(monkeypatch):
    waiting = asyncio.Event()
    cleaned = asyncio.Event()

    async def receive():
        waiting.set()
        try:
            await asyncio.Future()
        finally:
            cleaned.set()

    async def send(_):
        await waiting.wait()
        raise RuntimeError("The transport has already closed")

    subscription = AsyncMock()
    pubsub = MagicMock()
    pubsub.__aenter__.return_value = subscription
    monkeypatch.setattr(live.redis, "pubsub", lambda **_: pubsub)
    websocket = SimpleNamespace(
        headers={"origin": live.settings.frontend_origin},
        accept=AsyncMock(),
        receive=receive,
        send_json=send,
    )
    await live.stream(websocket, "audit:test", AsyncMock(return_value={"ready": True}))
    subscription.subscribe.assert_awaited_once_with("audit:test")
    assert cleaned.is_set()
    pubsub.__aexit__.assert_awaited_once()


async def test_runtime_audit_records_the_mutating_user_and_omits_variables():
    async with browser() as owner, browser() as admin:
        route, _ = await setup(owner, graph([node("start", "manual")]))
        root = route.split("/workflows/")[0]
        email = await create_account(admin)
        _, invitation = await invite(owner, root, email, "WORKSPACE", "ADMIN")
        assert (await decision(admin, invitation)).is_success
        admin_id = (await admin.get(API + "/auth/me")).json()["id"]
        run = await start(owner, route, None)
        runtime = f"{route}/executions/{run}/runtime"
        revision = (await admin.get(API + runtime)).json()["revision"]
        change = await write(
            admin,
            "PUT",
            runtime,
            json={"revision": revision, "variables": {"private": "test-omitted-variable"}},
        )
        assert change.is_success
        audit = await owner.get(API + root + "/audit-log")
        events = audit.json()["items"]
        event = next(item for item in events if item["action"] == "runtime.updated")
        assert event["actor_id"] == admin_id
        assert event["correlation_id"] == change.headers["x-request-id"]
        assert "test-omitted-variable" not in audit.text
