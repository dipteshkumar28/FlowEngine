from sqlalchemy import select

from app.models.account import User
from app.models.workspace import Project, Workflow, Workspace, WorkspaceMember
from app.services.accounts import GOOGLE_REQUIRED
from app.services.workspaces import POWER, project_permissions, stronger, workflow_permissions

# Only local, bounded operations are allowed. New node types opt in explicitly.
SANDBOX_NODES = frozenset(
    {
        "manual",
        "noop",
        "form",
        "if",
        "switch",
        "filter",
        "router",
        "paths",
        "merge",
        "split",
        "batch",
        "parallel",
        "stop",
        "continue",
        "set-fields",
        "edit-fields",
        "rename-fields",
        "remove-fields",
        "data-mapping",
        "json",
        "csv",
        "text",
        "number",
        "validation",
        "math",
    }
)
SANDBOX_REQUIRED = (
    "A verified Google account is required to run nodes outside the isolated sandbox."
)


def is_sandbox_node(node):
    return node.version == 1 and node.type in SANDBOX_NODES


async def execution_restriction(db, actor_id, workspace_id, workflow_id, graph, trigger, mode):
    actor = await db.get(User, actor_id) if actor_id else None
    if actor and actor.trusted_google:
        return None
    workspace = await db.get(Workspace, workspace_id) if workspace_id else None
    if (
        not actor
        or not (actor.password_hash or actor.google_sub)
        or not workspace
        or workspace.deleted_at is not None
        or mode != "TEST"
        or trigger not in {"MANUAL", "FORM"}
    ):
        return GOOGLE_REQUIRED
    workflow = await db.scalar(
        select(Workflow).outerjoin(Project, Workflow.project_id == Project.id).where(
            Workflow.id == workflow_id, Workflow.workspace_id == workspace_id,
            Workflow.deleted_at.is_(None), Project.deleted_at.is_(None),
        )
    )
    if not workflow:
        return "Workflow access is unavailable."
    if workspace.owner_id != actor_id:
        member = await db.get(WorkspaceMember, (workspace_id, actor_id))
        if workspace.kind != "COMPANY" or not member or member.revoked_at is not None:
            return "Workflow access is unavailable."
        projects = await project_permissions(db, workspace_id, actor_id)
        workflows = await workflow_permissions(db, workspace_id, actor_id)
        role = stronger(member.role, projects.get(workflow.project_id), workflows.get(workflow_id))
        if POWER[role] < POWER["EDITOR"]:
            return "Editor access is required to run this workflow."
    if any(not is_sandbox_node(node) for node in graph.nodes):
        return SANDBOX_REQUIRED
    return None
