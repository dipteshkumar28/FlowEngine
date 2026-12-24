import base64
import io
import re
import sqlite3
import zipfile
from uuid import uuid4

import pytest
from test_engine import graph, node

from app.engine.graph import compile_graph
from app.engine.templates import TEMPLATES
from app.engine.values import WorkflowError
from app.integrations.catalog import CONNECTORS, custom_catalog, provider_executor
from app.integrations.local_storage import extract, file_path, storage
from app.integrations.resource_runtime import sqlite_select
from app.nodes.registry import execute

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_selected_provider_operations_encode_identifiers_and_use_fixed_urls():
    seen = []

    async def http(url, method, headers, body, *, protocol_headers=None):
        seen.append((url, method, headers, body, protocol_headers))
        return {"status": 200, "body": {"ok": True}}

    definition = graph(
        [
            node(
                "github",
                "github",
                operation="Create issue",
                arguments={"owner": "my-team", "repo": "tools"},
                body={"title": "Example"},
            )
        ]
    )
    outputs, _, _, error = await execute(definition.nodes[0], None, {}, {}, http=http)
    assert error is None and outputs["main"]["status"] == 200
    assert seen == [
        (
            "https://api.github.com/repos/my-team/tools/issues",
            "POST",
            {},
            {"title": "Example"},
            {"Accept": "application/vnd.github+json"},
        )
    ]
    wrong_tenant = graph(
        [node("shopify", "shopify", arguments={"tenant": "https://outside.example"})]
    )
    _, _, _, error = await execute(wrong_tenant.nodes[0], None, {}, {}, http=http)
    assert "tenant name" in error
    assert len(seen) == 1


async def test_catalog_operations_have_valid_mock_routes(monkeypatch):
    class MockContext:
        async def http(self, url, method, headers, body, *, protocol_headers=None):
            assert url.startswith("https://")
            assert "{" not in url and "}" not in url
            assert method in {"GET", "POST", "PUT", "PATCH", "DELETE"}
            return {"status": 200, "mock": True, "body": {"ok": True}}

    for connector in CONNECTORS:
        execute_provider = provider_executor(connector)
        for label, operation in connector.operations.items():
            arguments = {field: "sample" for field in re.findall(r"{([^}]+)}", operation.path)}
            arguments.update({"server": "ci.example.com", "tenant": "sample-workspace"})
            if connector.slug == "whatsapp-business":
                arguments.update({"api_version": "v22.0", "phone": "12345"})
            result = await execute_provider(
                MockContext(),
                {
                    "operation": label,
                    "query": {"id": "eq.example"},
                    "arguments": arguments,
                    "body": {},
                },
            )
            assert result["status"] == 200
    monkeypatch.setenv(
        "FLOWENGINE_CUSTOM_NODES",
        '[{"slug":"custom-sample","label":"Sample","version":2,'
        '"origin":"https://example.com","operations":{"Read":{"method":"GET","path":"/data/{id}"}}}]',
    )
    (custom,) = tuple(custom_catalog())
    assert (custom.slug, custom.version) == ("custom-sample", 2)
    assert (
        await provider_executor(custom)(
            MockContext(),
            {
                "operation": "Read",
                "query": {},
                "arguments": {"id": "demo"},
                "body": None,
            },
        )
    )["mock"] is True


async def test_local_file_scoping_zip_limits_and_bound_sqlite_query(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWENGINE_FILE_ROOT", str(tmp_path))
    scope = uuid4()
    payload = base64.b64encode(b"name,amount\nSample,5").decode()
    assert storage(scope, "PRODUCTION", "Write", "test.csv", payload)["size"] == 20
    assert storage(scope, "PRODUCTION", "Read", "test.csv")["base64"] == payload
    with pytest.raises(WorkflowError):
        storage(uuid4(), "PRODUCTION", "Read", "test.csv")
    with pytest.raises(WorkflowError):
        file_path(scope, "PRODUCTION", "NUL.txt")

    fixture = file_path(scope, "PRODUCTION", "fixture.sqlite", create=True)
    with sqlite3.connect(fixture) as connection:
        connection.execute("CREATE TABLE sales (id INTEGER, total INTEGER)")
        connection.execute("INSERT INTO sales VALUES (?, ?)", (1, 15))
    rows = sqlite_select(
        scope,
        {
            "filename": "fixture.sqlite",
            "table": "sales",
            "filter_column": "id",
            "filter_value": 1,
            "limit": 3,
        },
    )
    assert rows == [{"id": 1, "total": 15}]
    changed = sqlite_select(
        scope,
        {
            "operation": "Update",
            "filename": "fixture.sqlite",
            "table": "sales",
            "filter_column": "id",
            "filter_value": 1,
            "values": {"total": 20},
            "limit": 3,
        },
    )
    assert changed == {"affected": 1}
    with sqlite3.connect(fixture) as connection:
        assert connection.execute("SELECT total FROM sales WHERE id = ?", (1,)).fetchone() == (20,)

    contents = io.BytesIO()
    with zipfile.ZipFile(contents, "w") as archive:
        archive.writestr("folder/test.csv", "sample")
    with pytest.raises(WorkflowError, match="without paths"):
        extract(
            type("Context", (), {"input": base64.b64encode(contents.getvalue()).decode()})(), {}
        )


async def test_csv_pdf_template_compiles_and_produces_pdf():
    assert len(TEMPLATES) >= 15
    template = next(item for item in TEMPLATES if item["label"] == "CSV-to-PDF")
    from app.schemas.flows import Graph

    plan = compile_graph(Graph.model_validate(template["graph"]))
    result = template["sample"]
    for key in plan.order:
        outputs, _, _, error = await execute(plan.nodes[key], result, {}, {})
        assert error is None
        result = outputs["main"]
    assert result["content_type"] == "application/pdf"
    assert base64.b64decode(result["base64"]).startswith(b"%PDF-1.4")
