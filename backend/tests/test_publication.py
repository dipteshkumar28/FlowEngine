import base64
import os
from uuid import UUID, uuid4

import pytest
from test_accounts import API, browser, create_account, write
from test_distributed import new_worker, poll
from test_engine import detail, graph, node, start
from test_workspaces import decision, invite, resource, workspace

from app.db.session import Session
from app.integrations import http_runtime
from app.models.vault import Credential
from app.queue.streams import Streams

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_company_approval_is_version_bound_and_test_http_never_sends(monkeypatch):
    sent = []

    async def outbound(url, method, headers, body, *, authenticated):
        sent.append((url, method))
        return {"status": 200, "body": {"live": True}}

    monkeypatch.setattr(http_runtime, "request_public", outbound)
    async with browser() as owner, browser() as employee:
        await create_account(owner)
        email = await create_account(employee)
        employee_id = (await employee.get(API + "/auth/me")).json()["id"]
        root = await workspace(owner, "Publication")
        _, token = await invite(owner, root, email, "WORKSPACE", role="VIEWER")
        assert (await decision(employee, token)).status_code == 200
        flow = await resource(owner, root, "workflows", "Integration")
        route = f"{root}/workflows/{flow['id']}"
        assigned = await write(
            owner, "PUT", route + "/assignment", json={"assignee_id": employee_id}
        )
        assert assigned.status_code == 200, assigned.text

        def definition(result):
            http = {
                **node("http", "http-request", url="https://example.com"),
                "mock_response": result,
            }
            return graph([node("start", "manual"), http], [("start", "http", "main")]).model_dump(
                mode="json"
            )

        async def review(client, action, **options):
            return await write(
                client, "POST", route + "/publication", json={"action": action, **options}
            )

        async def save(base, result):
            response = await write(
                employee,
                "POST",
                route + "/versions",
                json={"base_version": base, "graph": definition(result)},
            )
            assert response.status_code == 200, response.text

        await save(1, {"sample": 4})
        assert (await review(employee, "SUBMIT", version=2)).status_code == 409
        assert (
            await write(employee, "POST", route + "/executions", json={"mode": "PRODUCTION"})
        ).status_code == 422
        test_id = await start(employee, route, {"payload": 2})
        worker = await new_worker()
        streams = Streams(namespace=f"flowengine:publication:{uuid4()}")
        assert await poll(streams, test_id, worker) == 1
        assert await poll(streams, test_id, worker) == 1
        tested = await detail(employee, route, test_id)
        assert tested["status"] == "SUCCEEDED"
        assert tested["tasks"][-1]["outputs"]["main"]["mock"] is True
        assert sent == []
        submitted = await review(employee, "SUBMIT", version=2, comment="Ready for review")
        assert submitted.status_code == 200, submitted.text
        identifier = submitted.json()["review"]["id"]
        assert (await review(employee, "APPROVE", review_id=identifier)).status_code == 403
        denied = await review(owner, "REJECT", review_id=identifier)
        assert denied.status_code == 422
        rejected = await review(owner, "REJECT", review_id=identifier, comment="Check the response")
        assert rejected.status_code == 200, rejected.text
        second = await review(employee, "SUBMIT", version=2, comment="Verified response")
        assert second.status_code == 200, second.text
        identifier = second.json()["review"]["id"]
        comments = await review(owner, "COMMENT", review_id=identifier, comment="Verified input")
        assert comments.status_code == 200, comments.text
        assert (await review(owner, "APPROVE", review_id=identifier)).status_code == 200
        assert (await review(owner, "PUBLISH", review_id=identifier)).status_code == 200
        assert (await review(owner, "ACTIVATE")).status_code == 200
        await save(2, {"sample": 7})
        wrong_version = await write(
            employee, "POST", route + "/executions", json={"mode": "PRODUCTION", "version": 3}
        )
        assert wrong_version.status_code == 422
        accepted = await write(employee, "POST", route + "/executions", json={"mode": "PRODUCTION"})
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["version"] == 2
        run_id = UUID(accepted.json()["id"])
        await poll(streams, run_id, worker)
        await poll(streams, run_id, worker)
        assert sent == [("https://example.com", "GET")]
        assert (await detail(employee, route, run_id))["status"] == "SUCCEEDED"
        assert (await review(owner, "DEACTIVATE")).status_code == 200
        assert (
            await write(employee, "POST", route + "/executions", json={"mode": "PRODUCTION"})
        ).status_code == 422


async def test_credential_encryption_rotation_scope_and_test_credentials(monkeypatch):
    first_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    second_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    monkeypatch.setenv("FLOWENGINE_VAULT_ACTIVE_KEY", "one")
    monkeypatch.setenv("FLOWENGINE_VAULT_KEYS", '{"one":"' + first_key + '"}')
    secret = "test-" + uuid4().hex
    async with browser() as owner, browser() as outsider:
        await create_account(owner)
        await create_account(outsider)
        root = await workspace(owner, "Credential scope")
        flow = await resource(owner, root, "workflows", "Credential test")
        body = {
            "name": "Sample key",
            "mode": "TEST",
            "kind": "BEARER",
            "destination": "https://example.com",
            "workflow_id": flow["id"],
            "secrets": {"token": secret},
        }
        vault = root + "/credentials"
        created = await write(owner, "POST", vault, json=body)
        assert created.status_code == 201, created.text
        identifier = UUID(created.json()["id"])
        assert secret not in created.text and "ciphertext" not in created.json()
        async with Session() as db:
            saved = await db.get(Credential, identifier)
            assert secret.encode() not in saved.ciphertext
            assert saved.ciphertext.startswith(b"one.")
        assert (await outsider.get(API + vault)).status_code == 404
        monkeypatch.setenv("FLOWENGINE_VAULT_ACTIVE_KEY", "two")
        monkeypatch.setenv(
            "FLOWENGINE_VAULT_KEYS", '{"one":"' + first_key + '","two":"' + second_key + '"}'
        )
        endpoint = vault + "/" + str(identifier)
        rotated = await write(owner, "POST", endpoint + "/rotate", json={})
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["revision"] == 2
        monkeypatch.setenv("FLOWENGINE_VAULT_KEYS", '{"two":"' + second_key + '"}')
        assert (await write(owner, "POST", endpoint + "/test", json={})).json() == {
            "result": "MOCK",
            "connected": False,
        }
        test_graph = graph(
            [
                {
                    **node("http", "http-request", url="https://example.com"),
                    "credential_test_id": str(identifier),
                    "mock_response": {"ready": True},
                }
            ]
        )
        reply = await write(
            owner,
            "POST",
            root + "/workflows/" + flow["id"] + "/test-node",
            json={"graph": test_graph.model_dump(mode="json"), "node_id": "http"},
        )
        assert reply.json()["outputs"]["main"]["body"] == {"ready": True}
        assert secret not in reply.text
        production = await write(
            owner, "POST", vault, json={**body, "name": "Production key", "mode": "PRODUCTION"}
        )
        assert production.status_code == 201, production.text
        for changes in (
            {"credential_test_id": production.json()["id"]},
            {"parameters": {"url": "https://other.example"}},
        ):
            wrong = test_graph.model_copy(
                update={"nodes": [test_graph.nodes[0].model_copy(update=changes)]}
            )
            blocked = await write(
                owner,
                "POST",
                root + "/workflows/" + flow["id"] + "/test-node",
                json={"graph": wrong.model_dump(mode="json"), "node_id": "http"},
            )
            assert blocked.json()["status"] == "FAILED"
            assert secret not in blocked.text
        history = await owner.get(API + endpoint + "/history")
        assert {row["action"] for row in history.json()} == {"CREATED", "ROTATED", "TESTED", "USED"}
