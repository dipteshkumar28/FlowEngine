from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import UUID4
from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.security import require_csrf
from app.models.account import User, now
from app.models.workspace import (
    InvitationTarget,
    Project,
    ProjectGrant,
    Workflow,
    WorkflowGrant,
    WorkflowVersion,
    Workspace,
    WorkspaceEvent,
    WorkspaceMember,
)
from app.schemas.workspaces import (
    GrantRole,
    MemberRole,
    Transfer,
    WorkflowCreate,
    WorkspaceCreate,
    WorkspaceFields,
)
from app.services.accounts import (
    DB,
    Auth,
    can_send_workspace_email,
    lock_account,
    lock_user,
)
from app.services.workspaces import (
    account_workspace_notice,
    activity,
    authorize,
    end_member_access,
    enforce_project_limit,
    member_for_change,
    members_view,
    project_view,
    revoke_invitations,
    set_grant,
    workflow_view,
    workspace_view,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
write = [Depends(require_csrf)]


@router.get("")
async def list_workspaces(db: DB, auth: Auth):
    user_id = auth[0].id
    project_access = exists(
        select(ProjectGrant.project_id)
        .join(Project, Project.id == ProjectGrant.project_id)
        .where(
            ProjectGrant.workspace_id == Workspace.id,
            ProjectGrant.user_id == user_id,
            ProjectGrant.revoked_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    workflow_access = exists(
        select(WorkflowGrant.workflow_id)
        .join(Workflow, Workflow.id == WorkflowGrant.workflow_id)
        .outerjoin(Project, Project.id == Workflow.project_id)
        .where(
            WorkflowGrant.workspace_id == Workspace.id,
            WorkflowGrant.user_id == user_id,
            WorkflowGrant.revoked_at.is_(None),
            Workflow.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    rows = await db.execute(
        select(Workspace, WorkspaceMember.role)
        .outerjoin(
            WorkspaceMember,
            and_(
                WorkspaceMember.workspace_id == Workspace.id,
                WorkspaceMember.user_id == user_id,
                WorkspaceMember.revoked_at.is_(None),
            ),
        )
        .where(
            Workspace.deleted_at.is_(None),
            or_(
                Workspace.owner_id == user_id,
                and_(
                    WorkspaceMember.user_id.is_not(None),
                    or_(WorkspaceMember.role.is_not(None), project_access, workflow_access),
                ),
            ),
        )
        .order_by(Workspace.kind.desc(), Workspace.name, Workspace.id)
    )
    return [
        workspace_view(workspace, "OWNER" if workspace.owner_id == user_id else role)
        for workspace, role in rows
    ]


@router.post("", dependencies=write, status_code=201)
async def create_workspace(
    data: WorkspaceCreate,
    db: DB,
    auth: Auth,
    idempotency_key: UUID4 | None = Header(default=None, alias="Idempotency-Key"),
):
    user, _ = await lock_account(db, auth)
    fields = data.model_dump()
    workspace = Workspace(owner_id=user.id, **fields)
    if idempotency_key:
        workspace.id = uuid5(user.id, f"workspace:{idempotency_key}")
        existing = await db.get(Workspace, workspace.id)
        if existing:
            if (
                existing.owner_id != user.id
                or existing.deleted_at is not None
                or any(getattr(existing, key) != value for key, value in fields.items())
            ):
                raise HTTPException(409, "This workspace request has already been used. Start a new request.")
            return workspace_view(existing, "OWNER")
    db.add(workspace)
    try:
        await db.flush()
    except IntegrityError as exc:
        constraint = getattr(exc.orig.__cause__, "constraint_name", None)
        if constraint == "uq_personal_workspace_owner":
            raise HTTPException(
                409, "You already have a personal workspace. Apply migration 0017 to create another."
            ) from exc
        if constraint == "workspaces_pkey":
            raise HTTPException(409, "The workspace ID is already in use. Start a new request.") from exc
        raise
    activity(db, workspace.id, user.id, "workspace.created")
    await db.commit()
    return workspace_view(workspace, "OWNER")


@router.get("/{workspace_id}")
async def workspace_detail(workspace_id: UUID, db: DB, auth: Auth):
    access = await authorize(db, workspace_id, auth[0].id, operation="workspace.read")
    return {
        **workspace_view(access.workspace, access.role),
        "projects": [project_view(project, role) for project, role in access.projects.values()],
        "workflows": [workflow_view(flow, access) for flow, _ in access.workflows.values()],
    }


@router.patch("/{workspace_id}", dependencies=write)
async def edit_workspace(workspace_id: UUID, data: WorkspaceFields, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="workspace.edit", write=True, minimum="ADMIN"
    )
    access.workspace.name, access.workspace.description = data.name, data.description
    activity(db, workspace_id, access.actor_id, "workspace.updated")
    await db.commit()
    return workspace_view(access.workspace, access.role)


@router.delete("/{workspace_id}", dependencies=write, status_code=204)
async def delete_workspace(workspace_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="workspace.delete", write=True, minimum="OWNER"
    )
    access.workspace.deleted_at = now()
    await revoke_invitations(db, workspace_id)
    activity(db, workspace_id, access.actor_id, "workspace.deleted", security=True)
    await db.commit()


@router.post("/{workspace_id}/ownership", dependencies=write)
async def transfer_workspace(workspace_id: UUID, data: Transfer, db: DB, auth: Auth):
    successor = await lock_user(db, data.user_id)
    access = await authorize(
        db, workspace_id, auth[0].id, operation="workspace.transfer", write=True, minimum="OWNER",
    )
    if access.workspace.kind != "COMPANY":
        raise HTTPException(409, "Personal workspace ownership is tied to your account")
    member = await member_for_change(db, access, data.user_id)
    if not successor or not member.role:
        raise HTTPException(409, "Choose a verified workspace-wide member")
    former_owner = await db.get(WorkspaceMember, (workspace_id, access.actor_id))
    if former_owner:
        former_owner.role, former_owner.revoked_at = "ADMIN", None
    else:
        db.add(WorkspaceMember(workspace_id=workspace_id, user_id=access.actor_id, role="ADMIN"))
    member.role = None
    access.workspace.owner_id = data.user_id
    await db.execute(
        update(Workflow)
        .where(Workflow.workspace_id == workspace_id, Workflow.owner_id == access.actor_id)
        .values(owner_id=data.user_id)
    )
    activity(
        db,
        workspace_id,
        access.actor_id,
        "workspace.ownership_transferred",
        data.user_id,
        security=True,
    )
    await db.commit()
    return workspace_view(access.workspace, "ADMIN")


@router.post("/{workspace_id}/projects", dependencies=write, status_code=201)
async def create_project(workspace_id: UUID, data: WorkspaceFields, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="project.create", write=True, minimum="ADMIN"
    )
    project = Project(workspace_id=workspace_id, **data.model_dump())
    db.add(project)
    await db.flush()
    activity(db, workspace_id, access.actor_id, "project.created", project.id)
    await db.commit()
    return project_view(project, access.role)


@router.get("/{workspace_id}/projects/{project_id}")
async def get_project(workspace_id: UUID, project_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="project.read",
        project_id=project_id,
        minimum="VIEWER",
    )
    project, role = access.projects[project_id]
    return {
        **project_view(project, role),
        "workflows": [
            workflow_view(flow, access)
            for flow, _ in access.workflows.values()
            if flow.project_id == project_id
        ],
    }


@router.patch("/{workspace_id}/projects/{project_id}", dependencies=write)
async def edit_project(
    workspace_id: UUID, project_id: UUID, data: WorkspaceFields, db: DB, auth: Auth
):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="project.edit",
        write=True,
        project_id=project_id,
        minimum="ADMIN",
    )
    project, role = access.projects[project_id]
    project.name, project.description = data.name, data.description
    activity(db, workspace_id, access.actor_id, "project.updated", project_id)
    await db.commit()
    return project_view(project, role)


@router.delete("/{workspace_id}/projects/{project_id}", dependencies=write, status_code=204)
async def delete_project(workspace_id: UUID, project_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="project.delete",
        write=True,
        project_id=project_id,
        minimum="ADMIN",
    )
    access.projects[project_id][0].deleted_at = now()
    targets = [
        project_id,
        *(flow.id for flow, _ in access.workflows.values() if flow.project_id == project_id),
    ]
    from app.models.workspace import Invitation

    await revoke_invitations(
        db,
        workspace_id,
        Invitation.id.in_(
            select(InvitationTarget.invitation_id).where(InvitationTarget.resource_id.in_(targets))
        ),
    )
    activity(db, workspace_id, access.actor_id, "project.deleted", project_id, security=True)
    await db.commit()


@router.post("/{workspace_id}/workflows", dependencies=write, status_code=201)
async def create_workflow(workspace_id: UUID, data: WorkflowCreate, db: DB, auth: Auth):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="workflow.create",
        write=True,
        minimum="ADMIN",
        project_id=data.project_id,
    )
    flow = Workflow(
        workspace_id=workspace_id,
        owner_id=access.workspace.owner_id,
        created_by=access.actor_id,
        **data.model_dump(),
    )
    db.add(flow)
    await db.flush()
    db.add(
        WorkflowVersion(
            workflow_id=flow.id,
            number=1,
            definition={"nodes": [], "edges": []},
            author_id=access.actor_id,
        )
    )
    access.workflows[flow.id] = (flow, access.role)
    activity(db, workspace_id, access.actor_id, "workflow.created", flow.id)
    await db.commit()
    return workflow_view(flow, access)


@router.get("/{workspace_id}/workflows/{workflow_id}")
async def get_workflow(workspace_id: UUID, workflow_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="workflow.read",
        workflow_id=workflow_id,
        minimum="VIEWER",
    )
    result = workflow_view(access.workflows[workflow_id][0], access)
    result["version"] = await db.scalar(
        select(WorkflowVersion.number)
        .where(WorkflowVersion.workflow_id == workflow_id)
        .order_by(WorkflowVersion.number.desc())
        .limit(1)
    )
    return result


@router.patch("/{workspace_id}/workflows/{workflow_id}", dependencies=write)
async def edit_workflow(
    workspace_id: UUID, workflow_id: UUID, data: WorkspaceFields, db: DB, auth: Auth
):
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="workflow.edit",
        write=True,
        workflow_id=workflow_id,
        minimum="EDITOR",
    )
    flow = access.workflows[workflow_id][0]
    flow.name, flow.description = data.name, data.description
    activity(db, workspace_id, access.actor_id, "workflow.updated", workflow_id)
    await db.commit()
    return workflow_view(flow, access)


@router.get("/{workspace_id}/members")
async def list_members(workspace_id: UUID, db: DB, auth: Auth):
    access = await authorize(db, workspace_id, auth[0].id, operation="member.list", minimum="ADMIN")
    owner = await db.get(User, access.workspace.owner_id)
    members = await members_view(db, workspace_id)
    return [
        {
            "id": owner.id,
            "name": owner.name,
            "email": owner.email,
            "role": "OWNER",
            "projects": {},
            "workflows": {},
        },
        *[member for member in members if member["id"] != owner.id],
    ]


@router.patch("/{workspace_id}/members/{user_id}", dependencies=write, status_code=204)
async def edit_member(workspace_id: UUID, user_id: UUID, data: MemberRole, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="member.role", write=True, minimum="ADMIN",
    )
    member = await member_for_change(db, access, user_id, data.role)
    member.role = data.role
    await enforce_project_limit(db, member)
    if data.role != "ADMIN":
        from app.models.workspace import Invitation

        await revoke_invitations(db, workspace_id, Invitation.inviter_id == user_id)
    activity(
        db,
        workspace_id,
        access.actor_id,
        "member.role_changed",
        user_id,
        security=True,
        role=data.role,
    )
    await account_workspace_notice(
        db, user_id, "permission_changed", "Your FlowEngine workspace role changed.", workspace_id,
        allow_email=can_send_workspace_email(auth[0]),
    )
    await db.commit()


@router.delete("/{workspace_id}/members/{user_id}", dependencies=write, status_code=204)
async def revoke_member(workspace_id: UUID, user_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="member.revoke", write=True, minimum="ADMIN"
    )
    member = await member_for_change(db, access, user_id)
    user = await db.get(User, user_id)
    await end_member_access(db, member, user.email)
    activity(db, workspace_id, access.actor_id, "member.revoked", user_id, security=True)
    await account_workspace_notice(
        db, user_id, "member_removed", "Your access to a FlowEngine workspace was removed.",
        allow_email=can_send_workspace_email(auth[0]),
    )
    await db.commit()


async def change_grant(workspace_id, user_id, scope, resource_id, role, db, auth):
    kwargs = {"project_id" if scope == "PROJECT" else "workflow_id": resource_id}
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="grant.change",
        write=True,
        minimum="ADMIN",
        **kwargs,
    )
    member = await member_for_change(db, access, user_id)
    if role:
        if scope == "PROJECT":
            await enforce_project_limit(db, member, [resource_id])
        await set_grant(db, member, scope, resource_id, role)
    else:
        model = ProjectGrant if scope == "PROJECT" else WorkflowGrant
        grant = await db.get(model, (resource_id, user_id))
        if grant:
            grant.revoked_at = now()
    activity(
        db,
        workspace_id,
        access.actor_id,
        "grant.updated" if role else "grant.revoked",
        resource_id,
        security=True,
        user_id=str(user_id),
        scope=scope,
        role=role,
    )
    await account_workspace_notice(
        db,
        user_id,
        "permission_changed",
        "Your FlowEngine resource permissions changed.",
        workspace_id,
        allow_email=can_send_workspace_email(auth[0]),
    )
    await db.commit()


@router.put(
    "/{workspace_id}/members/{user_id}/projects/{resource_id}", dependencies=write, status_code=204
)
async def grant_project(
    workspace_id: UUID, user_id: UUID, resource_id: UUID, data: GrantRole, db: DB, auth: Auth
):
    await change_grant(workspace_id, user_id, "PROJECT", resource_id, data.role, db, auth)


@router.delete(
    "/{workspace_id}/members/{user_id}/projects/{resource_id}", dependencies=write, status_code=204
)
async def revoke_project(workspace_id: UUID, user_id: UUID, resource_id: UUID, db: DB, auth: Auth):
    await change_grant(workspace_id, user_id, "PROJECT", resource_id, None, db, auth)


@router.put(
    "/{workspace_id}/members/{user_id}/workflows/{resource_id}", dependencies=write, status_code=204
)
async def grant_workflow(
    workspace_id: UUID, user_id: UUID, resource_id: UUID, data: GrantRole, db: DB, auth: Auth
):
    await change_grant(workspace_id, user_id, "WORKFLOW", resource_id, data.role, db, auth)


@router.delete(
    "/{workspace_id}/members/{user_id}/workflows/{resource_id}", dependencies=write, status_code=204
)
async def revoke_workflow(workspace_id: UUID, user_id: UUID, resource_id: UUID, db: DB, auth: Auth):
    await change_grant(workspace_id, user_id, "WORKFLOW", resource_id, None, db, auth)


@router.get("/{workspace_id}/activity")
async def list_activity(workspace_id: UUID, db: DB, auth: Auth):
    await authorize(db, workspace_id, auth[0].id, operation="activity.list", minimum="ADMIN")
    events = await db.scalars(
        select(WorkspaceEvent)
        .where(WorkspaceEvent.workspace_id == workspace_id)
        .order_by(WorkspaceEvent.created_at.desc(), WorkspaceEvent.id.desc())
        .limit(100)
    )
    return [
        {
            field: getattr(event, field)
            for field in (
                "id",
                "actor_id",
                "action",
                "category",
                "resource_id",
                "created_at",
                "details",
            )
        }
        for event in events
    ]
