from base64 import b64encode
from urllib.parse import quote

from app.db.session import Session
from app.engine.values import WorkflowError
from app.integrations.workflow_limits import integration_quota
from app.models.workspace import Workflow, Workspace, WorkspaceMember
from app.nodes.network import request_public
from app.services.vault import (
    audit,
    credential_aad,
    decrypt_secret,
    request_headers,
    scoped_credential,
    verify_destination,
)
from app.services.workspaces import project_permissions, workflow_permissions


async def verify_actor(db, row, workflow, actor_id):
    workspace = await db.get(Workspace, workflow.workspace_id)
    if workspace.owner_id == actor_id:
        return
    member = await db.get(WorkspaceMember, (workspace.id, actor_id))
    if not member or member.revoked_at:
        raise WorkflowError("Credential access has been revoked")
    if member.role in {"EDITOR", "ADMIN"}:
        return
    projects = await project_permissions(db, workspace.id, actor_id)
    if projects.get(workflow.project_id) == "EDITOR":
        return
    if not row.project_id:
        workflows = await workflow_permissions(db, workspace.id, actor_id)
        if workflows.get(workflow.id) == "EDITOR":
            return
    raise WorkflowError("Credential scope requires Editor permission")


def secret_variants(values):
    return {
        variant
        for value in values
        for variant in (
            value,
            quote(value, safe=""),
            b64encode(value.encode()).decode(),
        )
        if variant
    }


def redact(value, needles):
    if isinstance(value, dict):
        return {redact(key, needles): redact(item, needles) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, needles) for item in value]
    if isinstance(value, str):
        if any(secret in value for secret in needles):
            return "[redacted]"
    return value


class HttpRuntime:
    def __init__(self, node, mode, workflow_id, actor_id, execution_id=None):
        self.node = node
        self.mode = mode
        self.workflow_id = workflow_id
        self.actor_id = actor_id
        self.execution_id = execution_id

    async def __call__(self, url, method, headers, body, *, protocol_headers=None):
        credential = (
            self.node.credential_test_id
            if self.mode == "TEST"
            else self.node.credential_production_id
        )
        fields, authentication = {}, {}
        if credential:
            async with Session.begin() as db:
                workflow = await db.get(Workflow, self.workflow_id)
                row = await scoped_credential(db, credential, workflow, self.mode, lock=True)
                await verify_actor(db, row, workflow, self.actor_id)
                verify_destination(row, url)
                fields = decrypt_secret(row.ciphertext, credential_aad(row))
                authentication = request_headers(row.kind, fields)
                audit(
                    db,
                    row,
                    "USED",
                    actor_id=self.actor_id,
                    execution_id=self.execution_id,
                    result="MOCK" if self.mode == "TEST" else "AUTHORIZED",
                )
        if self.mode == "TEST":
            return {
                "status": 200,
                "content_type": "application/json",
                "body": self.node.mock_response,
                "mock": True,
            }
        await integration_quota(self.node.type, credential or self.workflow_id)
        options = {"authenticated": authentication}
        if protocol_headers:
            options["protocol_headers"] = protocol_headers
        result = await request_public(url, method, headers, body, **options)
        confidential = [value for key, value in fields.items() if key != "header"]
        confidential.extend(authentication.values())
        return redact(result, secret_variants(confidential))
