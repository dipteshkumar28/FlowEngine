import json
import logging
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.email.transactional import enqueue_mail
from app.models.account import User, now
from app.models.workspace import (
    Invitation,
    Project,
    ProjectGrant,
    Workflow,
    WorkflowGrant,
    Workspace,
    WorkspaceEvent,
    WorkspaceMember,
)
from app.services.recovery import designated_demo_address, verified_mailbox

logger = logging.getLogger("flowengine")
POWER = {None: 0, "VIEWER": 1, "EDITOR": 2, "ADMIN": 3, "OWNER": 4}
OPEN_INVITATIONS = ("PENDING", "SENT", "FAILED")
PROJECT_LIMIT = 10


def add_personal(db: AsyncSession, user_id: UUID):
    db.add(Workspace(owner_id=user_id, kind="PERSONAL", name="Personal workspace"))


def activity(db, workspace_id, actor_id, action, resource_id=None, *, security=False, **details):
    db.add(
        WorkspaceEvent(
            workspace_id=workspace_id,
            actor_id=actor_id,
            action=action,
            resource_id=resource_id,
            category="SECURITY" if security else "ACTIVITY",
            details=details,
        )
    )


async def deny(db, actor_id, requested_workspace, action, *, visible=False, resource_id=None):
    await db.rollback()
    activity(
        db,
        requested_workspace if visible else None,
        actor_id,
        "access.denied",
        resource_id if visible else None,
        security=True,
        operation=action,
    )
    await db.commit()
    logger.warning(
        json.dumps(
            {
                "event": "workspace_access_denied",
                "actor_id": str(actor_id),
                "workspace_id": str(requested_workspace),
                "operation": action,
            }
        )
    )
    raise HTTPException(404, "This workspace or resource is unavailable")


@dataclass
class Access:
    workspace: Workspace
    actor_id: UUID
    role: str | None
    projects: dict[UUID, tuple[Project, str]]
    workflows: dict[UUID, tuple[Workflow, str]]

    @property
    def manager(self):
        return POWER[self.role] >= POWER["ADMIN"]


def stronger(*roles):
    return max(roles, key=POWER.__getitem__)


async def active_projects(db, workspace_id):
    return await db.scalars(
        select(Project)
        .where(Project.workspace_id == workspace_id, Project.deleted_at.is_(None))
        .order_by(Project.name, Project.id)
    )


async def active_workflows(db, workspace_id):
    return await db.scalars(
        select(Workflow)
        .outerjoin(Project, Project.id == Workflow.project_id)
        .where(
            Workflow.workspace_id == workspace_id,
            Workflow.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
        .order_by(Workflow.name, Workflow.id)
    )


async def project_permissions(db, workspace_id, user_id):
    return dict(
        (
            await db.execute(
                select(ProjectGrant.project_id, ProjectGrant.role)
                .join(Project, Project.id == ProjectGrant.project_id)
                .where(
                    ProjectGrant.workspace_id == workspace_id,
                    ProjectGrant.user_id == user_id,
                    ProjectGrant.revoked_at.is_(None),
                    Project.deleted_at.is_(None),
                )
            )
        ).all()
    )


async def workflow_permissions(db, workspace_id, user_id):
    return dict(
        (
            await db.execute(
                select(WorkflowGrant.workflow_id, WorkflowGrant.role)
                .join(Workflow, Workflow.id == WorkflowGrant.workflow_id)
                .outerjoin(Project, Project.id == Workflow.project_id)
                .where(
                    WorkflowGrant.workspace_id == workspace_id,
                    WorkflowGrant.user_id == user_id,
                    WorkflowGrant.revoked_at.is_(None),
                    Workflow.deleted_at.is_(None),
                    Project.deleted_at.is_(None),
                )
            )
        ).all()
    )


async def authorize(
    db,
    workspace_id,
    actor_id,
    *,
    operation,
    write=False,
    minimum=None,
    project_id=None,
    workflow_id=None,
):
    workspace = await db.scalar(
        select(Workspace)
        .where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
        .with_for_update(read=not write)
    )
    if not workspace:
        await deny(db, actor_id, workspace_id, operation)
    member = await db.get(WorkspaceMember, (workspace_id, actor_id))
    role = "OWNER" if workspace.owner_id == actor_id else None
    project_grants, workflow_grants = {}, {}
    if not role and member and not member.revoked_at:
        role = member.role
        project_grants = await project_permissions(db, workspace_id, actor_id)
        workflow_grants = await workflow_permissions(db, workspace_id, actor_id)
    if not role and not project_grants and not workflow_grants:
        await deny(db, actor_id, workspace_id, operation)
    # Apply authorized IDs at query time so unrelated objects never enter a scoped response.
    if role:
        projects = {
            row.id: (row, stronger(role, project_grants.get(row.id)))
            for row in await active_projects(db, workspace_id)
        }
        workflows = list(await active_workflows(db, workspace_id))
    else:
        projects = {
            row.id: (row, project_grants[row.id])
            for row in await db.scalars(
                select(Project)
                .where(Project.id.in_(project_grants))
                .order_by(Project.name, Project.id)
            )
        }
        workflows = list(
            await db.scalars(
                select(Workflow)
                .where(
                    Workflow.workspace_id == workspace_id,
                    Workflow.deleted_at.is_(None),
                    (Workflow.id.in_(workflow_grants)) | (Workflow.project_id.in_(projects)),
                )
                .order_by(Workflow.name, Workflow.id)
            )
        )
    by_workflow = {
        row.id: (
            row,
            stronger(role, project_grants.get(row.project_id), workflow_grants.get(row.id)),
        )
        for row in workflows
    }
    if project_id is not None:
        allowed = projects.get(project_id, (None, None))[1]
    elif workflow_id is not None:
        allowed = by_workflow.get(workflow_id, (None, None))[1]
    else:
        allowed = role
    if minimum and POWER[allowed] < POWER[minimum]:
        await deny(
            db,
            actor_id,
            workspace_id,
            operation,
            visible=True,
            resource_id=project_id or workflow_id,
        )
    return Access(workspace, actor_id, role, projects, by_workflow)


def workspace_view(workspace, role):
    return {
        "id": workspace.id,
        "slug": f"workspace-{workspace.id.hex}",
        "name": workspace.name,
        "description": workspace.description,
        "kind": workspace.kind,
        "role": role,
    }


def project_view(project, role):
    return {
        "id": project.id,
        "name": project.name,
        "description": project.description,
        "role": role,
    }


def workflow_view(workflow, access):
    return {
        "id": workflow.id,
        "name": workflow.name,
        "description": workflow.description,
        "project_id": workflow.project_id if workflow.project_id in access.projects else None,
        "role": access.workflows[workflow.id][1],
    }


async def member_for_change(db, access, user_id, requested_role=None):
    if user_id in {access.actor_id, access.workspace.owner_id}:
        await deny(db, access.actor_id, access.workspace.id, "member.change", visible=True)
    member = await db.get(WorkspaceMember, (access.workspace.id, user_id))
    if not member or member.revoked_at:
        await deny(db, access.actor_id, access.workspace.id, "member.change", visible=True)
    if access.role != "OWNER" and "ADMIN" in {member.role, requested_role}:
        await deny(db, access.actor_id, access.workspace.id, "member.change", visible=True)
    return member


async def enforce_project_limit(db, member, additions=()):
    # Every grant, invitation acceptance and role change holds this workspace's write lock.
    assigned = await project_permissions(db, member.workspace_id, member.user_id)
    if len(set(assigned).union(additions)) > PROJECT_LIMIT:
        raise HTTPException(409, "Employees can have at most 10 project assignments")


async def set_grant(db, member, scope, resource_id, role):
    model = ProjectGrant if scope == "PROJECT" else WorkflowGrant
    resource_field = "project_id" if scope == "PROJECT" else "workflow_id"
    grant = await db.get(model, (resource_id, member.user_id))
    if grant:
        grant.role = role
        grant.revoked_at = None
    else:
        db.add(
            model(
                workspace_id=member.workspace_id,
                user_id=member.user_id,
                role=role,
                **{resource_field: resource_id},
            )
        )


async def end_member_access(db, member, email):
    moment = now()
    member.revoked_at = moment
    member.role = None
    for model in (ProjectGrant, WorkflowGrant):
        await db.execute(
            update(model)
            .where(
                model.workspace_id == member.workspace_id,
                model.user_id == member.user_id,
                model.revoked_at.is_(None),
            )
            .values(revoked_at=moment)
        )
    await revoke_invitations(
        db,
        member.workspace_id,
        ((Invitation.recipient_id.is_(None)) & (Invitation.email == email))
        | (Invitation.recipient_id == member.user_id)
        | (Invitation.inviter_id == member.user_id),
    )


async def revoke_invitations(db, workspace_id, *conditions):
    await db.execute(
        update(Invitation)
        .where(
            Invitation.workspace_id == workspace_id,
            Invitation.status.in_(OPEN_INVITATIONS),
            *conditions,
        )
        .values(status="REVOKED", token_digest=None, updated_at=now())
    )


async def prepare_account_deletion(db, user_id):
    memberships = select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user_id)
    involved = (Invitation.inviter_id == user_id) | (Invitation.recipient_id == user_id)
    issued = select(Invitation.workspace_id).where(
        involved, Invitation.status.in_(OPEN_INVITATIONS)
    )
    locked = await db.scalars(
        select(Workspace)
        .where(
            Workspace.deleted_at.is_(None),
            or_(
                Workspace.owner_id == user_id,
                Workspace.id.in_(memberships),
                Workspace.id.in_(issued),
            ),
        )
        .order_by(Workspace.id)
        .with_for_update()
    )
    owned = [workspace for workspace in locked if workspace.owner_id == user_id]
    if any(workspace.kind == "COMPANY" for workspace in owned):
        raise HTTPException(
            409, "Transfer or delete your company workspaces before deleting your account"
        )
    for workspace in owned:
        workspace.deleted_at = now()
        activity(db, workspace.id, user_id, "workspace.deleted", security=True)
    # Acceptance and account deletion serialize on the affected workspace rows.
    await db.execute(
        update(Invitation)
        .where(
            involved,
            Invitation.status.in_(OPEN_INVITATIONS),
        )
        .values(status="REVOKED", token_digest=None, updated_at=now())
    )


async def members_view(db, workspace_id):
    rows = await db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.revoked_at.is_(None))
        .order_by(User.name, User.id)
    )
    return [
        {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": member.role,
            "projects": await project_permissions(db, workspace_id, user.id),
            "workflows": await workflow_permissions(db, workspace_id, user.id),
        }
        for member, user in rows
    ]


async def notify_invitation_recipient(db, invite, *, in_app=False):
    if in_app and invite.recipient_id is None:
        return
    recipient = await db.get(User, invite.recipient_id) if in_app else await db.scalar(
        select(User).where(User.email == invite.email, User.verified.is_(True))
    )
    if recipient is None:
        return
    await db.execute(
        select(
            func.flowengine_enqueue_notice(
                recipient.id,
                "invitation",
                None if in_app else invite.workspace_id,
                invite.id,
                None,
                False,
            )
        )
    )


async def account_workspace_notice(db, user_id, kind, message, workspace_id=None, *, allow_email):
    user = await db.get(User, user_id)
    if not user:
        return
    await db.execute(
        select(func.flowengine_enqueue_notice(user.id, kind, workspace_id, None, None, False))
    )
    demo = user.is_demo or designated_demo_address(user.email)
    if demo or (allow_email and verified_mailbox(user)):
        enqueue_mail(db, user.email, kind, "FlowEngine workspace update", message, simulated=demo)
