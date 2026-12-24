import json
import time
from pathlib import Path

import gevent
from locust import HttpUser, constant, task
from locust.exception import StopUser

ROOT = Path(__file__).resolve().parents[1] / "infrastructure" / "local"


class WorkflowUser(HttpUser):
    host = "http://localhost:18100"
    wait_time = constant(0.2)

    def on_start(self):
        # This scenario must never target the normal FlowEngine database or a hosted API.
        if self.environment.host and self.environment.host.rstrip("/") != self.host:
            raise StopUser("Run the benchmark only against the disposable Compose project")
        self.session = json.loads((ROOT / "benchmark-session.json").read_text(encoding="utf-8"))
        self.client.cookies.update(self.session["cookies"])
        self.client.headers.update({"Origin": self.host, "X-CSRF-Token": self.session["csrf"]})
        self.endpoint = "/api/v1" + self.session["url"] + "/executions"

    @task
    def run_workflow(self):
        started = time.perf_counter()
        error = None
        try:
            submitted = self.client.post(
                self.endpoint,
                name="Submit execution",
                json={"version": self.session["version"], "input": {"work": True}},
                timeout=5,
            )
            if submitted.status_code != 202:
                raise RuntimeError(f"Submission returned {submitted.status_code}")
            path = self.endpoint + "/" + submitted.json()["id"]
            while time.perf_counter() - started < 12:
                result = self.client.get(path, name="Check execution", timeout=5)
                if not result.ok:
                    raise RuntimeError(f"Status returned {result.status_code}")
                state = result.json()["status"]
                if state == "SUCCEEDED":
                    break
                if state in {"FAILED", "CANCELLED", "TIMED_OUT"}:
                    raise RuntimeError("Execution " + state.lower())
                gevent.sleep(0.12)
            else:
                raise RuntimeError("Workflow completion exceeded the safety time limit")
        except Exception as exc:
            error = exc
        finally:
            self.environment.events.request.fire(
                request_type="FLOW",
                name="Workflow end-to-end",
                response_time=(time.perf_counter() - started) * 1000,
                response_length=0,
                exception=error,
                context={},
            )
            stats = self.environment.stats.get("Workflow end-to-end", "FLOW")
            if stats.num_requests >= 12 and stats.fail_ratio > 0.1:
                gevent.spawn(self.environment.runner.quit)
