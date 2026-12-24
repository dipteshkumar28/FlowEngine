import asyncio
from dataclasses import replace
from uuid import UUID

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from test_accounts import API, browser, create_account, write
from test_workspaces import workspace

from app.db.session import Session
from app.engine.graph import compile_graph
from app.engine.runner import claim, run_claimed
from app.engine.templates import TEMPLATES
from app.engine.values import WorkflowError, evaluate
from app.models.workspace import WorkflowVersion
from app.nodes import network
from app.nodes.registry import REGISTRY, execute
from app.schemas.flows import Graph

pytestmark = pytest.mark.asyncio(loop_scope="session")


def node(key, slug, **parameters):
    return {"id": key, "type": slug, "parameters": parameters, "position": {"x": 0, "y": 0}}


def graph(nodes, links=(), variables=None):
    return Graph(
        nodes=nodes,
        edges=[
            {"id": f"e{index}", "source": source, "target": target, "sourceHandle": port}
            for index, (source, target, port) in enumerate(links)
        ],
        variables=variables or {},
    )


async def setup(client, definition):
    await create_account(client)
    root = await workspace(client, "Execution test")
    flow = await write(client, "POST", root + "/workflows", json={"name": "Test workflow"})
    path = root + "/workflows/" + flow.json()["id"]
    saved = await write(
        client,
        "POST",
        path + "/versions",
        json={
            "base_version": 1,
            "graph": definition.model_dump(mode="json"),
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["number"] == 2
    return path, flow.json()["id"]


async def start(client, path, value, trigger="MANUAL"):
    result = await write(
        client, "POST", path + "/executions", json={"input": value, "trigger": trigger}
    )
    assert result.status_code == 202, result.text
    return UUID(result.json()["id"])


async def run_one(execution_id):
    job = await claim(execution_id)
    assert job and job[0] == execution_id
    await run_claimed(*job)


async def detail(client, path, execution_id):
    response = await client.get(f"{API}{path}/executions/{execution_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def test_demo_account_runs_local_graph_and_cannot_reach_external_nodes(monkeypatch):
    async def unexpected_external_call(*_args, **_kwargs):
        pytest.fail("Sandbox invoked an external node")

    monkeypatch.setitem(
        REGISTRY,
        ("http-request", 1),
        replace(REGISTRY["http-request", 1], executor=unexpected_external_call),
    )
    async with browser() as demo, browser() as teammate:
        await create_account(demo, trusted=False)
        teammate_email = await create_account(teammate, trusted=False)
        company = await write(
            demo, "POST", "/workspaces", json={"name": "Restricted", "kind": "COMPANY"}
        )
        assert company.status_code == 201 and company.json()["role"] == "OWNER"
        workspace_id = company.json()["id"]
        root = f"/workspaces/{workspace_id}"
        assert (
            await write(demo, "POST", root + "/projects", json={"name": "Demo project"})
        ).status_code == 201
        assert (await demo.get(API + root + "/credentials")).status_code == 403
        flow = await write(demo, "POST", root + "/workflows", json={"name": "Sandbox"})
        assert flow.status_code == 201
        path = root + "/workflows/" + flow.json()["id"]
        local = graph(
            [node("start", "manual"), node("calc", "math", expression="input * 2")],
            [("start", "calc", "main")],
        )
        assert (
            await write(
                demo,
                "POST",
                path + "/versions",
                json={"base_version": 1, "graph": local.model_dump(mode="json")},
            )
        ).status_code == 200
        run_id = await start(demo, path, 3)
        await run_one(run_id)
        assert (await detail(demo, path, run_id))["status"] == "SUCCEEDED"
        invitation = await write(demo, "POST", root + "/invitations", json={
            "email": teammate_email, "scope": "WORKFLOW", "role": "EDITOR",
            "target_ids": [flow.json()["id"]], "delivery": "IN_APP",
        })
        assert invitation.status_code == 201
        accepted = await write(teammate, "POST", "/invitations/decision", json={
            "invitation_id": invitation.json()["id"], "decision": "ACCEPT",
        })
        assert accepted.status_code == 200
        shared_run = await start(teammate, path, 3)
        await run_one(shared_run)
        assert (await detail(teammate, path, shared_run))["status"] == "SUCCEEDED"
        assert (
            await write(demo, "POST", path + "/executions", json={"input": 3, "mode": "PRODUCTION"})
        ).status_code == 403
        external = graph(
            [node("start", "manual"), node("net", "http-request", url="https://example.com")],
            [("start", "net", "main")],
        ).model_dump(mode="json")
        assert (
            await write(
                demo,
                "POST",
                path + "/test-node",
                json={
                    "graph": external,
                    "node_id": "net",
                    "input": None,
                },
            )
        ).status_code == 403
        assert (
            await write(
                demo,
                "POST",
                path + "/versions",
                json={
                    "base_version": 2,
                    "graph": external,
                },
            )
        ).status_code == 200
        blocked = await write(demo, "POST", path + "/executions", json={"input": 3})
        assert blocked.status_code == 403
        assert "verified Google account" in blocked.json()["detail"]


async def test_graph_validation_and_expression_safety():
    for template in TEMPLATES:
        compile_graph(Graph.model_validate(template["graph"]))
    with pytest.raises(WorkflowError, match="cycle"):
        compile_graph(
            graph([node("a", "noop"), node("b", "noop")], [("a", "b", "main"), ("b", "a", "main")])
        )
    with pytest.raises(WorkflowError, match="existing"):
        compile_graph(graph([node("a", "noop")], [("a", "missing", "main")]))
    with pytest.raises(WorkflowError, match="unavailable"):
        compile_graph(graph([node("a", "noop"), node("b", "noop")], [("a", "b", "missing")]))
    assert (
        evaluate('input["amount"] * vars["scale"]', {"input": {"amount": 3}, "vars": {"scale": 4}})
        == 12
    )
    with pytest.raises(WorkflowError, match="Unsupported"):
        evaluate("input.keys()", {"input": {}})
    with pytest.raises(WorkflowError):
        evaluate("10 ** 4000000", {})


async def test_sequential_conditional_parallel_join_and_immutable_history(monkeypatch):
    reached = asyncio.Event()
    entered = 0

    async def barrier(ctx, params):
        nonlocal entered
        entered += 1
        if entered == 2:
            reached.set()
        await asyncio.wait_for(reached.wait(), timeout=2)
        return ctx.input

    monkeypatch.setitem(
        REGISTRY, ("noop", 1), replace(REGISTRY["noop", 1], executor=barrier, asynchronous=True)
    )
    definition = graph(
        [
            node("start", "manual"),
            node("calc", "math", expression='input * vars["scale"]'),
            node("test", "if", condition="input >= 4"),
            node("fan", "parallel"),
            node("left", "noop"),
            node("right", "noop"),
            node("other", "continue"),
            node("join", "merge", mode="join"),
        ],
        [
            ("start", "calc", "main"),
            ("calc", "test", "main"),
            ("test", "fan", "true"),
            ("test", "other", "false"),
            ("fan", "left", "branch-1"),
            ("fan", "right", "branch-2"),
            ("left", "join", "main"),
            ("right", "join", "main"),
            ("other", "join", "main"),
        ],
        {"scale": 2},
    )
    async with browser() as user, browser() as outsider:
        path, workflow_id = await setup(user, definition)
        await create_account(outsider)
        foreign = await workspace(outsider, "Other workspace")
        assert (
            await outsider.get(API + foreign + "/workflows/" + workflow_id + "/graph")
        ).status_code == 404
        assert (await outsider.get(API + path + "/versions")).status_code == 404
        conflict = await write(
            user,
            "POST",
            path + "/versions",
            json={"base_version": 1, "graph": {"nodes": [], "edges": []}},
        )
        assert conflict.status_code == 409
        execution_id = await start(user, path, 3)
        claims = await asyncio.gather(claim(execution_id), claim(execution_id))
        assert len([job for job in claims if job]) == 1
        await run_claimed(*next(job for job in claims if job))
        result = await detail(user, path, execution_id)
        assert result["status"] == "SUCCEEDED", result
        tasks = {task["node_id"]: task for task in result["tasks"]}
        assert tasks["other"]["status"] == "SKIPPED"
        assert tasks["join"]["outputs"] == {"main": [6, 6]}
        assert tasks["join"]["attempts"] == 1 and entered == 2
        assert (await outsider.get(f"{API}{path}/executions/{execution_id}")).status_code == 404
        async with Session() as db:
            with pytest.raises(IntegrityError):
                await db.execute(
                    update(WorkflowVersion)
                    .where(
                        WorkflowVersion.workflow_id == UUID(workflow_id),
                        WorkflowVersion.number == 2,
                    )
                    .values(definition={"nodes": [], "edges": []})
                )


async def test_loop_pause_resume_cancel_and_automatic_error_trigger():
    definition = graph(
        [
            node("begin", "manual"),
            node("repeat", "loop", iterations=5, expression="item + 2", **{"while": "item < 6"}),
            node("stop", "stop", fail=True, message="Expected workflow stop"),
            node("failure", "error"),
            node("log", "log", message='{{input["error"]}}'),
        ],
        [("begin", "repeat", "main"), ("repeat", "stop", "main"), ("failure", "log", "main")],
    )
    async with browser() as user:
        path, _ = await setup(user, definition)
        execution_id = await start(user, path, 0)
        ctrl = f"{path}/executions/{execution_id}/control"
        assert (await write(user, "POST", ctrl, json={"action": "PAUSE"})).json()[
            "status"
        ] == "PAUSED"
        assert await claim(execution_id) is None
        assert (await write(user, "POST", ctrl, json={"action": "RESUME"})).json()[
            "status"
        ] == "QUEUED"
        await run_one(execution_id)
        result = await detail(user, path, execution_id)
        assert result["status"] == "FAILED" and result["error"] == "Expected workflow stop"
        assert next(task for task in result["tasks"] if task["node_id"] == "repeat")["outputs"] == {
            "main": 6
        }
        history = (await user.get(API + path + "/executions")).json()
        child = next(item for item in history if item["parent_id"] == str(execution_id))
        await run_one(UUID(child["id"]))
        triggered = await detail(user, path, child["id"])
        assert triggered["status"] == "SUCCEEDED"
        assert next(task for task in triggered["tasks"] if task["node_id"] == "log")["logs"] == [
            "Expected workflow stop"
        ]
        cancelled = await start(user, path, 0)
        assert (
            await write(
                user, "POST", f"{path}/executions/{cancelled}/control", json={"action": "CANCEL"}
            )
        ).json()["status"] == "CANCELLED"
        assert await claim(cancelled) is None


async def test_running_cancellation_and_timeout(monkeypatch):
    entered = asyncio.Event()

    async def waiting(ctx, params):
        entered.set()
        await asyncio.sleep(10)
        return ctx.input

    monkeypatch.setitem(
        REGISTRY, ("noop", 1), replace(REGISTRY["noop", 1], executor=waiting, asynchronous=True)
    )
    step = node("step", "noop")
    step["settings"] = {"timeout": 1}
    async with browser() as user:
        path, _ = await setup(
            user,
            graph(
                [node("start", "form", required_fields=["email"]), step],
                [
                    ("start", "step", "main"),
                ],
            ),
        )
        execution_id = await start(user, path, {"email": "local@example.com"}, "FORM")
        worker = asyncio.create_task(run_one(execution_id))
        await asyncio.wait_for(entered.wait(), 3)
        response = await write(
            user, "POST", f"{path}/executions/{execution_id}/control", json={"action": "CANCEL"}
        )
        assert response.json()["status"] == "CANCELLING"
        await worker
        cancelled = await detail(user, path, execution_id)
        assert cancelled["status"] == "CANCELLED"
        assert cancelled["tasks"][-1]["status"] == "CANCELLED"

        execution_id = await start(user, path, {"email": "local@example.com"}, "FORM")
        await run_one(execution_id)
        timed = await detail(user, path, execution_id)
        assert timed["status"] == "FAILED"
        assert timed["tasks"][-1]["error"] == "Node exceeded its timeout"


@pytest.mark.parametrize(
    ("slug", "input_value", "params", "expected"),
    [
        ("set-fields", {"x": 1}, {"fields": {"y": "{{input['x'] + 1}}"}}, {"x": 1, "y": 2}),
        ("edit-fields", {"x": 1}, {"fields": {"x": 3, "y": 2}}, {"x": 3}),
        ("rename-fields", {"x": 1}, {"mapping": {"x": "y"}}, {"y": 1}),
        ("remove-fields", {"x": 1, "y": 2}, {"fields": ["x"]}, {"y": 2}),
        ("data-mapping", {"x": {"y": 2}}, {"mapping": {"a": "x.y"}}, {"a": 2}),
        ("json", "[1, 2]", {}, [1, 2]),
        ("csv", "name,age\nAda,20", {}, [{"name": "Ada", "age": "20"}]),
        ("html", "<p>hello</p><script>hidden</script>", {}, "hello"),
        ("aggregate", [1, 3], {"operation": "average"}, 2),
        ("sort", [3, 1, 2], {}, [1, 2, 3]),
        ("limit", [1, 2, 3], {"offset": 1, "count": 1}, [2]),
        ("remove-duplicates", [1, 3, 1], {}, [1, 3]),
        ("split-out", {"items": [1, 2]}, {}, [1, 2]),
        (
            "compare-datasets",
            [1, 2],
            {"other": [2, 3]},
            {"only_input": [1], "only_other": [3], "matching": [2]},
        ),
        ("text", " foo ", {}, "foo"),
        ("number", "12.5", {}, 12.5),
        ("date-time", "2026-01-01T05:00:00+05:00", {}, "2026-01-01T00:00:00+00:00"),
        ("math", 3, {"expression": "input + 2"}, 5),
        ("regex", "A42", {"pattern": "[0-9]+"}, ["42"]),
        ("validation", {"x": 1}, {"required_fields": ["x"]}, {"x": 1}),
        ("crypto", "abc", {"algorithm": "base64"}, "YWJj"),
        ("batch", [1, 2, 3], {"size": 2}, [[1, 2], [3]]),
        ("filter", [1, 3], {"condition": "item > 1"}, [3]),
    ],
)
async def test_transform_outputs(slug, input_value, params, expected):
    test = graph([node("test", slug, **params)]).nodes[0]
    outputs, _, _, error = await execute(test, input_value, {}, {})
    assert error is None and outputs == {"main": expected}


async def test_xml_compression_and_http_policy(monkeypatch):
    xml = graph([node("xml", "xml")]).nodes[0]
    assert (await execute(xml, "<root><child>yes</child></root>", {}, {}))[0]["main"]["children"][
        0
    ]["text"] == "yes"
    assert (await execute(xml, "<!DOCTYPE root><root/>", {}, {}))[3] == "Unsafe or invalid XML"
    compress, decompress = graph(
        [node("c", "compression"), node("d", "compression", mode="decompress")]
    ).nodes
    packed = (await execute(compress, "small value", {}, {}))[0]["main"]
    assert (await execute(decompress, packed, {}, {}))[0] == {"main": "small value"}
    for address in (
        "127.0.0.1",
        "10.0.0.5",
        "169.254.169.254",
        "::1",
        "::ffff:127.0.0.1",
        "fec0::1",
    ):
        with pytest.raises(WorkflowError):
            network.public_address(address)

    async def public(_host, _port):
        return "93.184.216.34"

    response_code = 200

    def provider(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["host"] == "example.com"
        assert request.extensions["sni_hostname"] == "example.com"
        return httpx.Response(
            response_code,
            stream=httpx.ByteStream(b'{"ok": true}'),
            headers={"location": "https://other.example/", "content-type": "application/json"},
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(network, "resolve_public", public)
    monkeypatch.setattr(
        network.httpx, "AsyncClient", lambda **_: client(transport=httpx.MockTransport(provider))
    )
    request = graph([node("request", "http-request", url="https://example.com/items")]).nodes[0]
    outputs, _, _, error = await execute(request, {}, {}, {})
    assert error is None and outputs["main"]["body"] == {"ok": True}
    response_code = 302
    assert (await execute(request, {}, {}, {}))[3] == "HTTP redirects are disabled"
