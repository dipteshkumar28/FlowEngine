import asyncio
import hmac
import json
import os
import time
from datetime import timedelta
from uuid import uuid4

import psutil
from fastapi import HTTPException, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.redis import redis
from app.db.session import Session
from app.models.account import now
from app.models.automation import Schedule
from app.models.distributed import TaskAttempt, TaskMessage, WorkerHeartbeat
from app.models.execution import Execution
from app.models.mail import TransactionalMail
from app.models.workspace import Invitation
from app.queue.config import queue_settings

REQUESTS = Counter(
    "flowengine_http_requests", "API requests by route and status", ("route", "method", "status")
)
LATENCY = Histogram(
    "flowengine_http_duration_seconds",
    "API elapsed time",
    ("route", "method"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10),
)
INSTANCE = uuid4().hex[:10]


class MetricsSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_METRICS_", extra="ignore"
    )
    token: SecretStr = SecretStr("")


def sample_prefix():
    return queue_settings().queue_namespace + ":metrics:"


async def pulse(role, good=True):
    process = psutil.Process(os.getpid())
    cpu = process.cpu_times()
    sample = {
        "role": role,
        "instance": INSTANCE,
        "up": int(good),
        "at": time.time(),
        "cpu": cpu.user + cpu.system,
        "rss": process.memory_info().rss,
    }
    try:
        await redis.set(sample_prefix() + role + ":" + INSTANCE, json.dumps(sample), ex=30)
    except RedisError:
        pass


async def worker_pulses(stop):
    while not stop.is_set():
        await pulse("worker")
        try:
            await asyncio.wait_for(stop.wait(), 5)
        except TimeoutError:
            continue


class Snapshot:
    def __init__(self, values):
        self.values = values

    def collect(self):
        for name, description, labels, samples in self.values:
            metric = GaugeMetricFamily(name, description, labels=labels)
            for tags, value in samples:
                metric.add_metric(tags, value)
            yield metric


async def database_metrics():
    stamp = now()
    async with Session() as db:
        await db.execute(text("SET LOCAL statement_timeout = '3000ms'"))
        counts = await db.execute(select(Execution.status, func.count()).group_by(Execution.status))
        states = [(list((state,)), total) for state, total in counts]
        recent, failed = (await db.execute(
            select(
                func.count(),
                func.count().filter(Execution.status.in_(["FAILED", "TIMED_OUT"])),
            ).where(
                Execution.finished_at >= stamp - timedelta(minutes=1),
                Execution.status.in_(["SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"]),
            )
        )).one()
        mail_failures = await db.scalar(
            select(func.count()).select_from(TransactionalMail).where(
                TransactionalMail.state.in_(["FAILED", "UNCERTAIN"]),
                TransactionalMail.expires_at > stamp,
            )
        )
        invite_failures = await db.scalar(
            select(func.count()).select_from(Invitation).where(
                Invitation.status == "PENDING",
                Invitation.email_delivery.in_(["FAILED", "UNCERTAIN"]),
                Invitation.expires_at > stamp,
            )
        )
        backlog = await db.scalar(
            select(func.count())
            .select_from(TaskMessage)
            .where(
                TaskMessage.published_at.is_(None),
                TaskMessage.topic == "task",
            )
        )
        dead = await db.scalar(
            select(func.count()).select_from(TaskMessage).where(TaskMessage.topic == "dead")
        )
        workers = await db.scalar(
            select(func.count())
            .select_from(WorkerHeartbeat)
            .where(
                WorkerHeartbeat.expires_at > stamp,
                WorkerHeartbeat.stopped_at.is_(None),
            )
        )
        retries = await db.scalar(
            select(func.count()).select_from(TaskAttempt).where(TaskAttempt.fence > 1)
        )
        schedule_lag = await db.scalar(
            select(func.min(Schedule.next_at)).where(
                Schedule.enabled.is_(True),
                Schedule.next_at <= stamp,
            )
        )
    return [
        ("flowengine_executions", "Durable executions by state", ["state"], states),
        (
            "flowengine_executions_last_minute",
            "Terminal executions in the previous minute",
            [],
            [([], recent)],
        ),
        ("flowengine_failed_executions_last_minute", "Failed executions in the previous minute", [], [([], failed)]),
        (
            "flowengine_email_delivery_issues",
            "Unexpired email deliveries with failed or uncertain outcomes",
            ["source"],
            [(["transactional"], mail_failures), (["invitation"], invite_failures)],
        ),
        ("flowengine_outbox_pending", "Unpublished task records", [], [([], backlog)]),
        ("flowengine_dead_letters", "Durable dead-letter records", [], [([], dead)]),
        (
            "flowengine_workers_active",
            "Workers with a current durable heartbeat",
            [],
            [([], workers)],
        ),
        ("flowengine_task_retries", "Recorded additional task attempts", [], [([], retries)]),
        (
            "flowengine_scheduler_lag_seconds",
            "Age of the oldest enabled due schedule",
            [],
            [([], (stamp - schedule_lag).total_seconds() if schedule_lag else 0)],
        ),
    ]


async def external_metrics():
    namespace = queue_settings().queue_namespace
    # Process gauges expire when a component stops reporting.
    keys = []
    async for key in redis.scan_iter(match=sample_prefix() + "*", count=100):
        keys.append(key)
        if len(keys) >= 100:
            break
    processes = [json.loads(value) for value in (await redis.mget(keys) if keys else []) if value]
    streams = []
    for name, suffix in (("tasks", ":tasks"), ("dead", ":dead")):
        streams.append(([name], await redis.xlen(namespace + suffix)))
    uptime = [([sample["role"], sample["instance"]], sample["up"]) for sample in processes]
    cpu = [([sample["role"], sample["instance"]], sample["cpu"]) for sample in processes]
    rss = [([sample["role"], sample["instance"]], sample["rss"]) for sample in processes]
    return [
        ("flowengine_redis_stream_length", "Retained Redis stream entries", ["stream"], streams),
        (
            "flowengine_component_up",
            "Latest component operation result",
            ["role", "instance"],
            uptime,
        ),
        (
            "flowengine_component_cpu_seconds_total",
            "Process CPU seconds",
            ["role", "instance"],
            cpu,
        ),
        ("flowengine_component_memory_bytes", "Resident process memory", ["role", "instance"], rss),
    ]


async def scrape(request: Request):
    token = MetricsSettings().token.get_secret_value()
    supplied = request.headers.get("Authorization", "")
    if not token or not supplied.isascii() or not hmac.compare_digest(supplied, "Bearer " + token):
        raise HTTPException(
            401, "Operator authorization required", headers={"WWW-Authenticate": "Bearer"}
        )
    collected = await asyncio.gather(database_metrics(), external_metrics(), return_exceptions=True)
    samples, health = [], []
    for label, result in zip(("postgres", "redis"), collected, strict=True):
        failed = isinstance(
            result, (SQLAlchemyError, RedisError, ValueError, OSError, TimeoutError)
        )
        if isinstance(result, BaseException) and not failed:
            raise result
        health.append(([label], 0 if failed else 1))
        if not failed:
            samples.extend(result)
    samples.append(("flowengine_dependency_up", "Dependency probe status", ["dependency"], health))
    registry = CollectorRegistry()
    registry.register(Snapshot(samples))
    return Response(
        content=generate_latest(REGISTRY) + generate_latest(registry),
        headers={"Content-Type": CONTENT_TYPE_LATEST},
    )
