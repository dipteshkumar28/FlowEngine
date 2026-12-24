import asyncio
from datetime import timedelta

from sqlalchemy import exists, select

from app.db.session import Session
from app.engine.durable import child_version
from app.engine.orchestrator import db_now, enqueue
from app.engine.states import RUN_TERMINAL
from app.engine.values import WorkflowError
from app.integrations.triggers import poll_provider, provider_allowed
from app.models.automation import Schedule, ScheduleOccurrence
from app.models.execution import Execution
from app.models.workspace import Workflow, WorkflowVersion
from app.queue.process import main
from app.scheduler.calendar import next_occurrence, previous_calendar_occurrence
from app.schemas.automation import ScheduleData
from app.schemas.flows import Graph
from app.services.publication import production_version

GRACE = timedelta(seconds=45)


async def active(db, schedule_id):
    return await db.scalar(
        select(
            exists(
                select(Execution.id)
                .join(
                    ScheduleOccurrence,
                    ScheduleOccurrence.execution_id == Execution.id,
                )
                .where(
                    ScheduleOccurrence.schedule_id == schedule_id,
                    Execution.status.not_in(RUN_TERMINAL),
                )
            )
        )
    )


async def current_version(db, schedule, config):
    workflow = await db.get(Workflow, schedule.workflow_id)
    # Verify the configuring actor still has workspace/workflow access.
    actor_context = Execution(workspace_id=workflow.workspace_id, actor_id=schedule.actor_id)
    latest = await child_version(db, actor_context, str(workflow.id))
    if config.environment == "PRODUCTION":
        return await production_version(db, workflow.id, config.version)
    if config.version is None:
        return latest
    version = await db.get(WorkflowVersion, (workflow.id, config.version))
    if version is None:
        raise WorkflowError("Scheduled workflow version is unavailable")
    return version


def due_items(config, planned, now):
    following = next_occurrence(config, planned)
    if config.mode != "ONCE" and now - planned > GRACE:
        if config.missed == "SKIP":
            return planned, next_occurrence(config, now), "SKIPPED"
        if config.missed == "LATEST":
            if config.mode == "INTERVAL":
                planned += timedelta(
                    seconds=((now - planned).days * 86400 + (now - planned).seconds)
                    // config.interval
                    * config.interval
                )
                return planned, next_occurrence(config, planned), None
            latest = previous_calendar_occurrence(config, now) or planned
            return latest, next_occurrence(config, latest), None
    return planned, following, None


async def tick(schedule_id=None):
    # One schedule per transaction keeps an adapter from holding locks for an entire batch.
    async with Session.begin() as db:
        now = await db_now(db)
        statement = select(Schedule).where(Schedule.enabled.is_(True), Schedule.next_at <= now)
        if schedule_id:
            statement = statement.where(Schedule.id == schedule_id)
        schedule = await db.scalar(
            statement.order_by(Schedule.next_at, Schedule.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if schedule is None:
            return False
        config = ScheduleData.model_validate(schedule.definition)
        planned, following, skipped = due_items(config, schedule.next_at, now)
        if config.overlap != "ALLOW" and not skipped and await active(db, schedule.id):
            if config.overlap == "QUEUE":
                # Retain the scheduled occurrence. A short persisted delay lets other schedules run.
                checkpoint = dict(schedule.checkpoint)
                checkpoint.setdefault("queued_for", planned.isoformat())
                schedule.checkpoint = checkpoint
                schedule.next_at = now + timedelta(seconds=5)
                return True
            skipped = "OVERLAP"
        if "queued_for" in schedule.checkpoint:
            from datetime import datetime

            planned = datetime.fromisoformat(schedule.checkpoint["queued_for"])
            following = next_occurrence(config, planned)
            schedule.checkpoint = {
                key: value for key, value in schedule.checkpoint.items() if key != "queued_for"
            }
        existing = await db.get(ScheduleOccurrence, (schedule.id, planned))
        if not existing:
            occurrence = ScheduleOccurrence(
                schedule_id=schedule.id, scheduled_at=planned, status=skipped or "QUEUED"
            )
            db.add(occurrence)
            if not skipped:
                try:
                    version = await current_version(db, schedule, config)
                    value = config.input
                    if config.provider:
                        workflow = await db.get(Workflow, schedule.workflow_id)
                        if not provider_allowed(config.provider, workflow.workspace_id):
                            raise WorkflowError(
                                "This workspace has no access to the managed trigger source"
                            )
                    if config.provider and config.environment == "PRODUCTION":
                        value, next_checkpoint = await asyncio.wait_for(
                            poll_provider(
                                config.provider, config.provider_config, schedule.checkpoint
                            ),
                            12,
                        )
                        schedule.checkpoint = next_checkpoint
                        if value is None:
                            occurrence.status = "NO_CHANGE"
                    if not config.provider or value is not None:
                        run = await enqueue(
                            db,
                            version,
                            Graph.model_validate(version.definition),
                            schedule.actor_id,
                            "EVENT",
                            config.trigger_node,
                            value,
                            key=f"schedule:{schedule.id}:{planned.isoformat()}",
                            mode=config.environment,
                        )
                        occurrence.execution_id = run.id
                    schedule.last_error = None
                except (WorkflowError, TimeoutError) as exc:
                    occurrence.status = "FAILED"
                    schedule.last_error = str(exc)[:400] or "Schedule adapter timed out"
        schedule.next_at = following
        if following is None:
            schedule.enabled = False
        return True


async def service():
    for _ in range(10):
        if not await tick():
            break


if __name__ == "__main__":
    main(service, interval=0.5, role="scheduler")
