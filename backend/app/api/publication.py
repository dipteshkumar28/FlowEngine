from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException
from sqlalchemy import exists, select

from app.api.editor import FLOW, show_version, version_of, workflow_access, write
from app.core.config import settings
from app.email.gmail_delivery import send_notice
from app.engine.values import WorkflowError
from app.models.account import User
from app.models.execution import Execution
from app.models.publication import (
    WorkflowAssignment,
    WorkflowPublication,
    WorkflowReview,
    WorkflowReviewEvent,
)
from app.models.workspace import WorkflowGrant, WorkspaceMember
from app.schemas.publication import AssignmentData, ReviewData
from app.services.accounts import DB, Auth, require_google

router = APIRouter(tags=["publication"])


def review_view(row):
    return {key: getattr(row, key) for key in ("id", "version", "author_id", "state", "created_at")}


def publication_view(row):
    if row is not None:
        return {key: getattr(row, key) for key in ("version", "review_id", "active", "updated_at")}


def event(db, workflow_id, actor_id, action, review_id=None, comment=""):
    db.add(
        WorkflowReviewEvent(
            workflow_id=workflow_id,
            review_id=review_id,
            actor_id=actor_id,
            action=action,
            comment=comment,
        )
    )


@router.get(FLOW + "/publication")
async def history(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    access = await workflow_access(db, auth, workspace_id, workflow_id, "publication.read")
    assignment = await db.get(WorkflowAssignment, workflow_id)
    publication = await db.get(WorkflowPublication, workflow_id)
    reviews = await db.scalars(
        select(WorkflowReview)
        .where(
            WorkflowReview.workflow_id == workflow_id,
        )
        .order_by(WorkflowReview.created_at.desc())
        .limit(50)
    )
    items = await db.scalars(
        select(WorkflowReviewEvent)
        .where(
            WorkflowReviewEvent.workflow_id == workflow_id,
        )
        .order_by(WorkflowReviewEvent.created_at.desc())
        .limit(100)
    )
    return {
        "assignee_id": assignment.assignee_id if assignment else None,
        "workspace_kind": access.workspace.kind,
        "publication": publication_view(publication),
        "reviews": [review_view(row) for row in reviews],
        "events": [
            {
                key: getattr(row, key)
                for key in (
                    "id",
                    "review_id",
                    "actor_id",
                    "action",
                    "comment",
                    "created_at",
                )
            }
            for row in items
        ],
    }


@router.put(FLOW + "/assignment", dependencies=write)
async def assign(workspace_id: UUID, workflow_id: UUID, data: AssignmentData, db: DB, auth: Auth):
    require_google(auth[0])
    access = await workflow_access(
        db, auth, workspace_id, workflow_id, "publication.assign", edit=True, lock=True
    )
    if access.role != "OWNER" or access.workspace.kind != "COMPANY":
        raise HTTPException(403, "Only the company workspace owner can assign a workflow")
    version = await version_of(db, workflow_id)
    if version.definition.get("nodes"):
        raise HTTPException(409, "Assign an empty workflow")
    if await db.get(WorkflowAssignment, workflow_id):
        raise HTTPException(409, "This workflow already has an assignment")
    employee = await db.get(WorkspaceMember, (workspace_id, data.assignee_id))
    if not employee or employee.revoked_at or employee.user_id == access.actor_id:
        raise HTTPException(422, "Choose an active company employee")
    grant = await db.get(WorkflowGrant, (workflow_id, employee.user_id))
    if grant is None:
        grant = WorkflowGrant(
            workflow_id=workflow_id, user_id=employee.user_id, workspace_id=workspace_id
        )
        db.add(grant)
    grant.role, grant.revoked_at = "EDITOR", None
    db.add(
        WorkflowAssignment(
            workflow_id=workflow_id, assignee_id=employee.user_id, assigned_by=access.actor_id
        )
    )
    event(db, workflow_id, access.actor_id, "ASSIGNED")
    await db.commit()
    result = {"assignee_id": employee.user_id}
    if data.notify_gmail:
        result["mail"] = await notify(
            db, access, workflow_id, employee.user_id, "ASSIGNMENT", workflow_id
        )
    return result


async def notify(db, access, workflow_id, recipient_id, purpose, reservation):
    recipient = await db.get(User, recipient_id)
    if recipient is None or not recipient.trusted_google:
        return "UNAVAILABLE"
    link = f"{settings.frontend_origin}/workspaces/{access.workspace.id}/workflow/{workflow_id}"
    description = (
        "assigned a workflow to you"
        if purpose == "ASSIGNMENT"
        else "submitted a workflow for review"
    )
    subject = "FlowEngine workflow " + (
        "assignment" if purpose == "ASSIGNMENT" else "approval request"
    )
    try:
        await send_notice(
            uuid5(reservation, purpose),
            access.actor_id,
            recipient.email,
            subject,
            f"{access.workspace.name} {description}.\n\n{link}",
            purpose,
        )
        return "SENT"
    except WorkflowError:
        return "FAILED"


@router.get(FLOW + "/publication/compare")
async def compare(
    workspace_id: UUID, workflow_id: UUID, base: int, target: int, db: DB, auth: Auth
):
    await workflow_access(db, auth, workspace_id, workflow_id, "publication.compare")
    return {
        "base": show_version(await version_of(db, workflow_id, base), True),
        "target": show_version(await version_of(db, workflow_id, target), True),
    }


async def submit(db, workflow_id, actor_id, version):
    latest = await version_of(db, workflow_id)
    if version is None or latest.number != version or not latest.definition.get("nodes"):
        raise HTTPException(409, "Submit the current saved workflow version")
    tested = await db.scalar(
        select(
            exists().where(
                Execution.workflow_id == workflow_id,
                Execution.version == version,
                Execution.mode == "TEST",
                Execution.status == "SUCCEEDED",
                Execution.actor_id == actor_id,
            )
        )
    )
    if not tested:
        raise HTTPException(409, "Successfully test this exact saved version before submitting")
    outstanding = list(
        await db.scalars(
            select(WorkflowReview).where(
                WorkflowReview.workflow_id == workflow_id,
                WorkflowReview.state == "SUBMITTED",
            )
        )
    )
    for row in outstanding:
        if row.version == version:
            raise HTTPException(409, "This version is already under review")
        row.state = "SUPERSEDED"
        event(db, workflow_id, actor_id, "SUPERSEDED", row.id)
    review = WorkflowReview(workflow_id=workflow_id, version=version, author_id=actor_id)
    db.add(review)
    await db.flush()
    return review


async def review_action(db, access, workflow_id, data):
    action = data.action
    is_manager = access.role in {"OWNER", "ADMIN"}
    publication = await db.get(WorkflowPublication, workflow_id, with_for_update=True)
    review = await db.get(WorkflowReview, data.review_id) if data.review_id else None
    if review and review.workflow_id != workflow_id:
        raise HTTPException(404, "Workflow review is unavailable")
    if action == "SUBMIT":
        assignment = await db.get(WorkflowAssignment, workflow_id)
        if assignment and assignment.assignee_id != access.actor_id and not is_manager:
            raise HTTPException(403, "Only the assigned employee can submit this workflow")
        review = await submit(db, workflow_id, access.actor_id, data.version)
    elif action == "COMMENT":
        if not review or not data.comment.strip():
            raise HTTPException(422, "Choose a review and enter a comment")
        if not is_manager and review.author_id != access.actor_id:
            raise HTTPException(403, "Only the submitter and workspace reviewers can comment")
    else:
        if not is_manager:
            raise HTTPException(403, "Workspace Owner or Admin access is required")
        if action in {"APPROVE", "REJECT"}:
            if not review or review.state != "SUBMITTED":
                raise HTTPException(409, "The review is no longer awaiting a decision")
            if access.workspace.kind == "COMPANY" and review.author_id == access.actor_id:
                raise HTTPException(403, "Another workspace reviewer must decide this submission")
            if action == "REJECT" and not data.comment.strip():
                raise HTTPException(422, "Explain the reason for rejecting this version")
            review.state = "APPROVED" if action == "APPROVE" else "REJECTED"
        elif action == "PUBLISH":
            if not review or review.state != "APPROVED":
                raise HTTPException(409, "Only an approved version can be published")
            if not publication:
                publication = WorkflowPublication(workflow_id=workflow_id)
                db.add(publication)
            publication.version, publication.review_id = review.version, review.id
            publication.published_by, publication.active = access.actor_id, False
        elif action in {"ACTIVATE", "DEACTIVATE"}:
            if not publication:
                raise HTTPException(409, "Publish an approved version first")
            review = await db.get(WorkflowReview, publication.review_id)
            if (
                review is None
                or review.state != "APPROVED"
                or review.version != publication.version
            ):
                raise HTTPException(409, "Publication requires approval of the exact version")
            publication.active = action == "ACTIVATE"
    event(
        db,
        workflow_id,
        access.actor_id,
        action,
        review.id if review else None,
        data.comment.strip(),
    )
    return review, publication


@router.post(FLOW + "/publication", dependencies=write)
async def transition(workspace_id: UUID, workflow_id: UUID, data: ReviewData, db: DB, auth: Auth):
    require_google(auth[0])
    access = await workflow_access(
        db,
        auth,
        workspace_id,
        workflow_id,
        "publication." + data.action.lower(),
        edit=True,
        lock=True,
    )
    review, publication = await review_action(db, access, workflow_id, data)
    await db.commit()
    if publication:
        await db.refresh(publication)
    result = {
        "review": review_view(review) if review else None,
        "publication": publication_view(publication),
    }
    if data.action == "SUBMIT" and data.notify_gmail:
        result["mail"] = await notify(
            db, access, workflow_id, access.workspace.owner_id, "APPROVAL", review.id
        )
    return result
