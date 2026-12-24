from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select

from app.api.editor import write
from app.core.redis import limit
from app.engine.values import WorkflowError
from app.integrations.resource_runtime import probe_resource
from app.models.account import now
from app.models.vault import Credential, CredentialEvent
from app.nodes.network import request_public
from app.schemas.vault import CredentialCreate, CredentialRotate, CredentialUpdate
from app.services.accounts import DB, Auth, require_google
from app.services.vault import (
    HTTP_KINDS,
    audit,
    credential_aad,
    decrypt_secret,
    destination_origin,
    encrypt_secret,
    request_headers,
    validated_secrets,
)
from app.services.workspaces import authorize

router = APIRouter(tags=["credentials"])
PATH = "/workspaces/{workspace_id}/credentials"


def view(row):
    return {
        key: getattr(row, key)
        for key in (
            "id",
            "name",
            "kind",
            "mode",
            "destination",
            "project_id",
            "workflow_id",
            "revision",
            "created_at",
            "updated_at",
        )
    }


async def access_for(
    db, auth, workspace_id, action, *, project_id=None, workflow_id=None, edit=False
):
    require_google(auth[0])
    access = await authorize(
        db,
        workspace_id,
        auth[0].id,
        operation="credential." + action,
        write=edit,
        project_id=project_id,
        workflow_id=workflow_id,
        minimum="VIEWER" if project_id or workflow_id else None,
    )
    if edit and access.role not in {"OWNER", "ADMIN"}:
        raise HTTPException(
            403, "Workspace Owner or Admin access is required to manage credentials"
        )
    return access


async def row_for(db, auth, workspace_id, credential_id, action, *, edit=False):
    # Acquire the workspace authorization lock before a credential write lock.
    access = await access_for(db, auth, workspace_id, action, edit=edit)
    row = await db.scalar(
        select(Credential)
        .where(
            Credential.id == credential_id,
            Credential.workspace_id == workspace_id,
            Credential.deleted_at.is_(None) if action != "history" else True,
        )
        .with_for_update(read=not edit)
    )
    if not row or not (row.project_id in access.projects or row.workflow_id in access.workflows):
        raise HTTPException(404, "Credential is unavailable")
    return row


@router.get(PATH)
async def list_credentials(workspace_id: UUID, db: DB, auth: Auth, workflow_id: UUID | None = None):
    access = await access_for(db, auth, workspace_id, "list", workflow_id=workflow_id)
    projects = list(access.projects)
    workflows = list(access.workflows)
    if workflow_id is not None:
        workflows = [workflow_id]
        project = access.workflows[workflow_id][0].project_id
        projects = [project] if project in access.projects else []
    rows = await db.scalars(
        select(Credential)
        .where(
            Credential.workspace_id == workspace_id,
            Credential.deleted_at.is_(None),
            Credential.project_id.in_(projects) | Credential.workflow_id.in_(workflows),
        )
        .order_by(Credential.name, Credential.id)
        .limit(250)
    )
    return [view(row) for row in rows]


@router.post(PATH, dependencies=write, status_code=201)
async def create(workspace_id: UUID, data: CredentialCreate, db: DB, auth: Auth):
    await access_for(
        db,
        auth,
        workspace_id,
        "create",
        project_id=data.project_id,
        workflow_id=data.workflow_id,
        edit=True,
    )
    value = validated_secrets(data.kind, data.secrets)
    row = Credential(
        id=uuid4(),
        workspace_id=workspace_id,
        project_id=data.project_id,
        workflow_id=data.workflow_id,
        created_by=auth[0].id,
        name=data.name,
        kind=data.kind,
        mode=data.mode,
        destination=destination_origin(data.destination, data.kind),
        revision=1,
    )
    row.ciphertext = encrypt_secret(value, credential_aad(row))
    db.add(row)
    await db.flush()
    audit(db, row, "CREATED", actor_id=auth[0].id)
    await db.commit()
    return view(row)


@router.patch(PATH + "/{credential_id}", dependencies=write)
async def edit(workspace_id: UUID, credential_id: UUID, data: CredentialUpdate, db: DB, auth: Auth):
    row = await row_for(db, auth, workspace_id, credential_id, "edit", edit=True)
    row.name = data.name
    audit(db, row, "EDITED", actor_id=auth[0].id)
    await db.commit()
    await db.refresh(row)
    return view(row)


@router.post(PATH + "/{credential_id}/rotate", dependencies=write)
async def rotate(
    workspace_id: UUID, credential_id: UUID, data: CredentialRotate, db: DB, auth: Auth
):
    row = await row_for(db, auth, workspace_id, credential_id, "rotate", edit=True)
    fields = (
        validated_secrets(row.kind, data.secrets)
        if data.secrets is not None
        else decrypt_secret(row.ciphertext, credential_aad(row))
    )
    row.revision += 1
    row.ciphertext = encrypt_secret(fields, credential_aad(row))
    audit(db, row, "ROTATED", actor_id=auth[0].id)
    await db.commit()
    await db.refresh(row)
    return view(row)


@router.delete(PATH + "/{credential_id}", dependencies=write)
async def remove(workspace_id: UUID, credential_id: UUID, db: DB, auth: Auth):
    row = await row_for(db, auth, workspace_id, credential_id, "delete", edit=True)
    row.deleted_at = now()
    row.ciphertext = b""
    audit(db, row, "DELETED", actor_id=auth[0].id)
    await db.commit()
    return {"deleted": True}


@router.get(PATH + "/{credential_id}/history")
async def history(workspace_id: UUID, credential_id: UUID, db: DB, auth: Auth):
    row = await row_for(db, auth, workspace_id, credential_id, "history")
    events = await db.scalars(
        select(CredentialEvent)
        .where(
            CredentialEvent.credential_id == row.id,
        )
        .order_by(CredentialEvent.created_at.desc())
        .limit(100)
    )
    return [
        {
            key: getattr(item, key)
            for key in (
                "id",
                "actor_id",
                "execution_id",
                "action",
                "result",
                "created_at",
            )
        }
        for item in events
    ]


@router.post(PATH + "/{credential_id}/test", dependencies=write)
async def connection_test(
    workspace_id: UUID, credential_id: UUID, request: Request, db: DB, auth: Auth
):
    await limit(request, "credential-test", 12, identity=str(auth[0].id))
    row = await row_for(db, auth, workspace_id, credential_id, "test", edit=True)
    fields = decrypt_secret(row.ciphertext, credential_aad(row))
    if row.mode == "TEST":
        audit(db, row, "TESTED", actor_id=auth[0].id, result="MOCK")
        await db.commit()
        return {"result": "MOCK", "connected": False}
    await db.commit()
    connected = False
    try:
        if row.kind in HTTP_KINDS:
            await request_public(
                row.destination + "/",
                "HEAD",
                {},
                None,
                authenticated=request_headers(row.kind, fields),
            )
        else:
            await probe_resource(row, fields)
        connected = True
    except WorkflowError:
        pass
    audit(db, row, "TESTED", actor_id=auth[0].id, result="OK" if connected else "FAILED")
    await db.commit()
    return {"result": "LIVE", "connected": connected}
