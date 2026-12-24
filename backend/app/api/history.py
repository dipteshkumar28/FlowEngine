from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import String, cast, func, or_, select

from app.api.editor import run_view
from app.models.automation import Schedule
from app.models.distributed import TaskAttempt, WorkflowWait
from app.models.execution import Execution
from app.models.monitoring import AuditEvent
from app.models.publication import WorkflowReview
from app.models.workspace import Workflow
from app.services.accounts import DB, Auth
from app.services.workspaces import authorize

router = APIRouter(tags=["history"])
WORKSPACE = "/workspaces/{workspace_id}"
Status = Literal[
    "QUEUED",
    "RUNNING",
    "WAITING",
    "PAUSING",
    "PAUSED",
    "CANCELLING",
    "CANCELLED",
    "SUCCEEDED",
    "FAILED",
    "TIMED_OUT",
]
Mode = Literal["TEST", "PRODUCTION"]


async def permitted(db, auth, workspace_id, action):
    return await authorize(db, workspace_id, auth[0].id, operation=action)


def selected_history(access, workflow_id, status, mode, search, days):
    if workflow_id is not None and workflow_id not in access.workflows:
        raise HTTPException(404, "Workflow is unavailable")
    query = (
        select(Execution, Workflow.name)
        .join(Workflow, Workflow.id == Execution.workflow_id)
        .where(
            Execution.workflow_id.in_(access.workflows),
            Execution.created_at >= datetime.now(UTC) - timedelta(days=days),
        )
    )
    if workflow_id:
        query = query.where(Execution.workflow_id == workflow_id)
    if status:
        query = query.where(Execution.status == status)
    if mode:
        query = query.where(Execution.mode == mode)
    if search and search.strip():
        term = search.strip()
        query = query.where(
            or_(
                Workflow.name.icontains(term, autoescape=True),
                cast(Execution.id, String).icontains(term, autoescape=True),
            )
        )
    return query


@router.get(WORKSPACE + "/execution-history")
async def execution_history(
    workspace_id: UUID,
    db: DB,
    auth: Auth,
    workflow_id: UUID | None = None,
    status: Status | None = None,
    mode: Mode | None = None,
    search: Annotated[str, Query(max_length=100)] = "",
    days: Annotated[int, Query(ge=1, le=365)] = 30,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 25,
    export: bool = False,
):
    access = await permitted(
        db, auth, workspace_id, "execution.export" if export else "execution.history"
    )
    query = selected_history(access, workflow_id, status, mode, search, days)
    total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    order = query.order_by(Execution.created_at.desc(), Execution.id.desc())
    if export and total > 1000:
        raise HTTPException(422, "Narrow the filters to export at most 1,000 executions")
    rows = await db.execute(
        order.limit(1000) if export else order.offset((page - 1) * size).limit(size)
    )
    result = {
        "items": [run_view(run) | {"workflow_name": name} for run, name in rows],
        "total": total,
        "page": page,
        "size": size,
    }
    if export:
        return JSONResponse(
            jsonable_encoder(result),
            headers={"Content-Disposition": 'attachment; filename="flowengine-executions.json"'},
        )
    return result


@router.get(WORKSPACE + "/analytics")
async def analytics(
    workspace_id: UUID, db: DB, auth: Auth, days: Annotated[int, Query(ge=1, le=90)] = 14
):
    access = await permitted(db, auth, workspace_id, "analytics.read")
    workflow_ids = list(access.workflows)
    since = datetime.now(UTC) - timedelta(days=days)
    duration = func.extract("epoch", Execution.finished_at - Execution.started_at)
    criteria = (Execution.workflow_id.in_(workflow_ids), Execution.created_at >= since)
    counts = (
        await db.execute(
            select(
                func.count().label("executions"),
                func.count().filter(Execution.status == "SUCCEEDED").label("succeeded"),
                func.count().filter(Execution.status.in_(["FAILED", "TIMED_OUT"])).label("failed"),
                func.count()
                .filter(Execution.status.in_(["SUCCEEDED", "FAILED", "TIMED_OUT"]))
                .label("finished"),
                func.avg(duration).label("mean_seconds"),
            ).where(*criteria)
        )
    ).one()
    episode = func.date_trunc("day", func.timezone("UTC", Execution.created_at))
    daily = (
        await db.execute(
            select(
                episode.label("day"),
                func.count().label("executions"),
                func.count().filter(Execution.status == "SUCCEEDED").label("succeeded"),
                func.count().filter(Execution.status.in_(["FAILED", "TIMED_OUT"])).label("failed"),
                func.avg(duration).label("mean_seconds"),
            )
            .where(*criteria)
            .group_by(episode)
            .order_by(episode)
        )
    ).all()
    retries = await db.scalar(
        select(func.count())
        .select_from(TaskAttempt)
        .join(Execution, Execution.id == TaskAttempt.execution_id)
        .where(*criteria, TaskAttempt.fence > 1)
    )
    schedules = await db.scalar(
        select(func.count())
        .select_from(Schedule)
        .where(Schedule.workflow_id.in_(workflow_ids), Schedule.enabled.is_(True))
    )
    awaiting_review = await db.scalar(
        select(func.count())
        .select_from(WorkflowReview)
        .where(WorkflowReview.workflow_id.in_(workflow_ids), WorkflowReview.state == "SUBMITTED")
    )
    awaiting_runtime = await db.scalar(
        select(func.count())
        .select_from(WorkflowWait)
        .join(Execution, Execution.id == WorkflowWait.execution_id)
        .where(
            Execution.workflow_id.in_(workflow_ids),
            Execution.status.in_(["WAITING", "RUNNING", "PAUSED", "PAUSING"]),
            WorkflowWait.kind == "approval",
            WorkflowWait.status == "WAITING",
        )
    )
    return {
        "days": days,
        "workflows": len(workflow_ids),
        "executions": counts.executions,
        "succeeded": counts.succeeded,
        "failed": counts.failed,
        "success_rate": round(counts.succeeded / counts.finished * 100, 1)
        if counts.finished
        else None,
        "mean_seconds": round(float(counts.mean_seconds), 2)
        if counts.mean_seconds is not None
        else None,
        "retries": retries,
        "active_schedules": schedules,
        "pending_approvals": awaiting_review + awaiting_runtime,
        "daily": [
            {
                "date": row.day.date().isoformat(),
                "executions": row.executions,
                "succeeded": row.succeeded,
                "failed": row.failed,
                "mean_seconds": round(float(row.mean_seconds), 2)
                if row.mean_seconds is not None
                else None,
            }
            for row in daily
        ],
    }


@router.get(WORKSPACE + "/audit-log")
async def audit_log(
    workspace_id: UUID, db: DB, auth: Auth, page: Annotated[int, Query(ge=1, le=1000)] = 1
):
    await authorize(db, workspace_id, auth[0].id, operation="audit.read", minimum="ADMIN")
    query = select(AuditEvent).where(AuditEvent.workspace_id == workspace_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .offset((page - 1) * 30)
        .limit(30)
    )
    return {
        "total": total,
        "page": page,
        "size": 30,
        "items": [
            {
                key: getattr(row, key)
                for key in (
                    "id",
                    "actor_id",
                    "resource_id",
                    "action",
                    "created_at",
                    "correlation_id",
                    "details",
                )
            }
            for row in rows
        ],
    }
