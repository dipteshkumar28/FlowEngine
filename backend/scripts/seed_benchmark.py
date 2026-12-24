import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx

BASE = "http://localhost:18100"
LOCAL = Path(__file__).resolve().parents[1] / "infrastructure" / "local"


def prepare():
    LOCAL.mkdir(parents=True, exist_ok=True)
    config = LOCAL / "benchmark.env"
    if not config.exists():
        with config.open("x", encoding="utf-8") as stream:
            stream.write(
                "\n".join(
                    (
                        "APP_ENV=development",
                        "COOKIE_SECURE=false",
                        "JWT_SECRET=" + secrets.token_hex(48),
                        "DATABASE_URL=postgresql+asyncpg://flowengine:disposable-benchmark-only@postgres:5432/flowengine",
                        "REDIS_URL=redis://redis:6379/0",
                        "FRONTEND_ORIGIN=" + BASE,
                        "FLOWENGINE_QUEUE_NAMESPACE=flowengine:benchmark",
                        "FLOWENGINE_EXECUTION_RATE=3000",
                        "FLOWENGINE_WORKER_CONCURRENCY=2",
                        "FLOWENGINE_WORKSPACE_CONCURRENCY=12",
                        "FLOWENGINE_METRICS_TOKEN=" + secrets.token_urlsafe(32),
                    )
                )
                + "\n"
            )
    return config


def seed():
    config = prepare()
    secrets_by_name = dict(
        line.split("=", 1) for line in config.read_text().splitlines() if "=" in line
    )
    email, password = f"bench-{uuid4().hex}@example.com", secrets.token_urlsafe(21)
    with httpx.Client(base_url=BASE, headers={"Origin": BASE}, timeout=12) as client:

        def submit(route, data):
            csrf = client.get("/api/v1/auth/csrf")
            csrf.raise_for_status()
            result = client.post(
                "/api/v1" + route, json=data, headers={"X-CSRF-Token": csrf.json()["token"]}
            )
            result.raise_for_status()
            return result.json()

        submit(
            "/auth/signup", {"name": "FlowEngine benchmark", "email": email, "password": password}
        )
        submit("/auth/login", {"email": email, "password": password})
        workspaces = client.get("/api/v1/workspaces")
        workspaces.raise_for_status()
        workspace = workspaces.json()[0]["id"]
        flow_url = "/workspaces/" + workspace + "/workflows"
        workflow = submit(flow_url, {"name": "Isolated parallel benchmark"})["id"]
        workflow_url = flow_url + "/" + workflow
        ids = [f"branch-{i}" for i in range(6)]
        graph = {
            "nodes": [
                {
                    "id": key,
                    "type": "manual" if key == "start" else "noop",
                    "position": {"x": i * 120, "y": 0},
                }
                for i, key in enumerate(["start", *ids])
            ],
            "edges": [
                {"id": f"edge-{i}", "source": "start", "target": key, "sourceHandle": "main"}
                for i, key in enumerate(ids)
            ],
        }
        version = submit(workflow_url + "/versions", {"base_version": 1, "graph": graph})["number"]
        session = {
            "url": workflow_url,
            "cookies": dict(client.cookies),
            "version": version,
            "csrf": client.get("/api/v1/auth/csrf").json()["token"],
            "metrics_token": secrets_by_name["FLOWENGINE_METRICS_TOKEN"],
        }
        (LOCAL / "benchmark-session.json").write_text(json.dumps(session), encoding="utf-8")
    print("Created an isolated test workspace and a seven-node workflow.")


if __name__ == "__main__":
    import sys

    if "--prepare" in sys.argv:
        prepare()
    else:
        seed()
