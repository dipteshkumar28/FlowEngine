import asyncio
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select, update

from app.core.config import settings
from app.core.redis import limit
from app.core.security import digest, random_token, require_csrf
from app.email.delivery import DeliveryUncertain, GmailSender, email_delivery_state
from app.email.gmail_delivery import deliver_gmail
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.models.account import User, now
from app.models.monitoring import Notification
from app.models.workspace import Invitation, InvitationTarget, Workspace, WorkspaceMember
from app.schemas.workspaces import InviteCreate, InviteDecision, InviteProof
from app.services.accounts import (
    DB,
    Auth,
    can_send_workspace_email,
    lock_account,
)
from app.services.recovery import designated_demo_address
from app.services.workspaces import (
    OPEN_INVITATIONS,
    account_workspace_notice,
    activity,
    authorize,
    deny,
    enforce_project_limit,
    notify_invitation_recipient,
    project_permissions,
    set_grant,
    stronger,
    workflow_permissions,
)

router = APIRouter(tags=["invitations"])
write = [Depends(require_csrf)]
INVITES = "/workspaces/{workspace_id}/invitations"


def effective_status(invite):
    if invite.status in OPEN_INVITATIONS and invite.expires_at <= now():
        return "EXPIRED"
    return invite.status


async def invitation_view(db, invite):
    return {
        "id": invite.id,
        "email": invite.email,
        "role": invite.role,
        "scope": invite.scope,
        "status": "PENDING"
        if effective_status(invite) in ("SENT", "FAILED")
        else effective_status(invite),
        "email_delivery": invite.email_delivery
        or (invite.status if invite.status in ("SENT", "FAILED") else "UNKNOWN"),
        "expires_at": invite.expires_at,
        "created_at": invite.created_at,
        "target_ids": await target_ids(db, invite.id),
    }


async def target_ids(db, invitation_id):
    return list(
        await db.scalars(
            select(InvitationTarget.resource_id)
            .where(InvitationTarget.invitation_id == invitation_id)
            .order_by(InvitationTarget.resource_id)
        )
    )


async def expire_invitations(db, workspace_id):
    expired = await db.execute(
        update(Invitation)
        .where(
            Invitation.workspace_id == workspace_id,
            Invitation.status.in_(OPEN_INVITATIONS),
            Invitation.expires_at <= now(),
        )
        .values(status="EXPIRED", token_digest=None, updated_at=now())
        .returning(Invitation.id)
    )
    for invite_id in expired.scalars():
        activity(db, workspace_id, None, "invitation.expired", invite_id, security=True)


async def check_targets(db, access, scope, ids, operation):
    resources = access.projects if scope == "PROJECT" else access.workflows
    if scope != "WORKSPACE" and (not ids or not set(ids).issubset(resources)):
        await deny(db, access.actor_id, access.workspace.id, operation, visible=True)


def rotate_invitation(invite):
    raw = random_token()
    invite.token_digest = digest(raw)
    invite.status = "PENDING"
    invite.email_delivery = "PENDING"
    invite.expires_at = now() + timedelta(days=3)
    invite.updated_at = now()
    return raw


async def deliver(db, workspace, invite, raw, actor_id, channel="SYSTEM"):
    invite_id, workspace_id, key = invite.id, workspace.id, invite.token_digest
    link = f"{settings.frontend_origin}/invitation#token={raw}"
    inviter = await db.get(User, actor_id, populate_existing=True)
    if invite.recipient_id:
        recipient = await db.get(User, invite.recipient_id)
        if recipient is None:
            raise HTTPException(409, "This invitation's recipient is no longer registered")
        invite.email = recipient.email
    else:
        recipient = await db.scalar(select(User).where(User.email == invite.email))
    if channel == "IN_APP":
        if recipient is None:
            raise HTTPException(409, "Choose an existing FlowEngine account for in-app delivery")
        invite.recipient_id = recipient.id
    if channel != "IN_APP" and not can_send_workspace_email(inviter):
        raise HTTPException(403, "Verify your email before sending email invitations. Use an in-app link.")
    if channel != "IN_APP" and (
        designated_demo_address(invite.email) or (recipient and recipient.is_demo)
    ):
        raise HTTPException(409, "Use in-app delivery for demo addresses")
    if channel == "IN_APP" or (channel == "SYSTEM" and email_delivery_state() == "disabled"):
        invite.email_delivery = "NOT_REQUESTED" if channel == "IN_APP" else "DISABLED"
        if channel == "IN_APP":
            await notify_invitation_recipient(db, invite, in_app=True)
        await db.commit()
        view = await invitation_view(db, invite)
        if channel == "IN_APP":
            view["invitation_url"] = link
            view["delivery_message"] = "Invitation sent in app. No email was sent."
        else:
            view["delivery_message"] = "System email delivery is currently unavailable."
        return view
    expiry = invite.expires_at.strftime("%Y-%m-%d at %H:%M UTC")
    body = (
        f"{inviter.name} ({inviter.email}) invited you to FlowEngine.\n\n"
        f"Workspace: {workspace.name}\nAssigned role: {invite.role.title()}\nExpires: {expiry}\n\n"
        f"{link}&accept=1"
    )
    await db.commit()
    subject = "Your FlowEngine workspace invitation"
    delivery_id = uuid5(invite.id, key)
    try:
        if channel == "GMAIL":
            for attempt in range(2):
                try:
                    await deliver_gmail(
                        delivery_id, actor_id, None, invite.email, subject, body, "INVITATION"
                    )
                    break
                except RetryableWorkflowError:
                    if attempt:
                        raise
                    await asyncio.sleep(1.25)
        else:
            async with asyncio.timeout(12):
                await GmailSender().deliver(invite.email, subject, body, delivery_id)
        status = "SENT"
    except (DeliveryUncertain, TimeoutError):
        status = "UNCERTAIN"
    except (HTTPException, WorkflowError):
        status = "FAILED"
    result = await db.execute(
        update(Invitation)
        .where(
            Invitation.id == invite_id,
            Invitation.token_digest == key,
            Invitation.status == "PENDING",
            Invitation.email_delivery == "PENDING",
        )
        .values(email_delivery=status, updated_at=now())
        .returning(Invitation.id)
    )
    if result.scalar_one_or_none():
        if status == "SENT":
            await notify_invitation_recipient(db, invite)
        activity(
            db,
            workspace_id,
            actor_id,
            "invitation." + status.lower(),
            invite_id,
            security=status == "FAILED",
        )
    await db.commit()
    await db.refresh(invite)
    view = await invitation_view(db, invite)
    if invite.token_digest == key:
        view["delivery_message"] = {
            "SENT": "Gmail accepted the invitation email.",
            "FAILED": "Gmail could not send the invitation. Use Resend to try again.",
            "UNCERTAIN": "Gmail delivery could not be confirmed. Check the inbox before resending.",
        }[status]
    return view


@router.get(INVITES)
async def list_invitations(workspace_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="invitation.list", minimum="ADMIN", write=True
    )
    await expire_invitations(db, workspace_id)
    invites = await db.scalars(
        select(Invitation)
        .where(Invitation.workspace_id == workspace_id)
        .order_by(Invitation.created_at.desc(), Invitation.id.desc())
    )
    result = [
        await invitation_view(db, invite)
        for invite in invites
        if access.role == "OWNER" or invite.role != "ADMIN"
    ]
    await db.commit()
    return result


@router.post(INVITES, dependencies=write, status_code=201)
async def create_invitation(
    workspace_id: UUID, data: InviteCreate, request: Request, db: DB, auth: Auth
):
    actor = auth[0]
    await limit(request, "workspace-invite", 30, identity=str(actor.id))
    access = await authorize(
        db, workspace_id, actor.id, operation="invitation.create", minimum="ADMIN", write=True,
    )
    if access.workspace.kind != "COMPANY":
        raise HTTPException(409, "Invitations are available in company workspaces")
    if data.role == "ADMIN" and access.role != "OWNER":
        await deny(db, actor.id, workspace_id, "invitation.admin", visible=True)
    email = data.email.casefold()
    recipient = await db.scalar(select(User).where(User.email == email))
    if email == actor.email or (recipient and recipient.id == access.workspace.owner_id):
        raise HTTPException(409, "Choose another recipient")
    if recipient and data.scope == "WORKSPACE":
        member = await db.get(WorkspaceMember, (workspace_id, recipient.id))
        if member and member.revoked_at is None and member.role:
            raise HTTPException(409, "This user is already a workspace member")
    await check_pending_invitation(db, workspace_id, email, recipient)
    await check_targets(db, access, data.scope, data.target_ids, "invitation.target")
    invite = Invitation(
        workspace_id=workspace_id,
        inviter_id=actor.id,
        email=email,
        scope=data.scope,
        role=data.role,
    )
    raw = rotate_invitation(invite)
    db.add(invite)
    await db.flush()
    db.add_all(
        [
            InvitationTarget(invitation_id=invite.id, resource_id=resource_id)
            for resource_id in data.target_ids
        ]
    )
    activity(
        db,
        workspace_id,
        actor.id,
        "invitation.created",
        invite.id,
        scope=data.scope,
        role=data.role,
    )
    return await deliver(db, access.workspace, invite, raw, actor.id, data.delivery)


async def check_pending_invitation(db, workspace_id, email, recipient, exclude_id=None):
    await expire_invitations(db, workspace_id)
    match = Invitation.email == email
    if recipient:
        match = or_(match, Invitation.recipient_id == recipient.id)
    query = select(Invitation.id).where(
        Invitation.workspace_id == workspace_id, Invitation.status.in_(OPEN_INVITATIONS), match
    )
    if exclude_id:
        query = query.where(Invitation.id != exclude_id)
    if await db.scalar(query.limit(1)):
        raise HTTPException(409, "This user already has a pending invitation")


async def managed_invitation(db, access, invitation_id):
    invite = await db.get(Invitation, invitation_id)
    if (
        not invite
        or invite.workspace_id != access.workspace.id
        or (invite.role == "ADMIN" and access.role != "OWNER")
    ):
        await deny(db, access.actor_id, access.workspace.id, "invitation.manage", visible=True)
    return invite


@router.post(INVITES + "/{invitation_id}/resend", dependencies=write)
async def resend_invitation(
    workspace_id: UUID,
    invitation_id: UUID,
    request: Request,
    db: DB,
    auth: Auth,
    delivery: Literal["SYSTEM", "GMAIL", "IN_APP"] = "SYSTEM",
):
    await limit(request, "workspace-invite", 30, identity=str(auth[0].id))
    access = await authorize(
        db, workspace_id, auth[0].id, operation="invitation.resend", minimum="ADMIN", write=True,
    )
    invite = await managed_invitation(db, access, invitation_id)
    if effective_status(invite) not in {*OPEN_INVITATIONS, "EXPIRED"}:
        raise HTTPException(409, "This invitation is closed")
    recipient = await db.get(User, invite.recipient_id) if invite.recipient_id else await db.scalar(
        select(User).where(User.email == invite.email)
    )
    await check_pending_invitation(
        db, workspace_id, recipient.email if recipient else invite.email, recipient, invite.id
    )
    await check_targets(
        db, access, invite.scope, await target_ids(db, invite.id), "invitation.target"
    )
    invite.inviter_id = access.actor_id
    raw = rotate_invitation(invite)
    activity(db, workspace_id, access.actor_id, "invitation.resent", invite.id)
    return await deliver(db, access.workspace, invite, raw, access.actor_id, delivery)


@router.delete(INVITES + "/{invitation_id}", dependencies=write, status_code=204)
async def revoke_invitation(workspace_id: UUID, invitation_id: UUID, db: DB, auth: Auth):
    access = await authorize(
        db, workspace_id, auth[0].id, operation="invitation.revoke", minimum="ADMIN", write=True
    )
    invite = await managed_invitation(db, access, invitation_id)
    if effective_status(invite) not in OPEN_INVITATIONS:
        raise HTTPException(409, "This invitation is closed")
    invite.status, invite.token_digest, invite.updated_at = "REVOKED", None, now()
    activity(db, workspace_id, access.actor_id, "invitation.revoked", invite.id, security=True)
    await db.commit()


async def issuer_can_invite(db, invite, workspace):
    if not invite.inviter_id:
        return False
    if workspace.owner_id == invite.inviter_id:
        return True
    if invite.role == "ADMIN":
        return False
    member = await db.get(WorkspaceMember, (workspace.id, invite.inviter_id))
    return bool(member and not member.revoked_at and member.role == "ADMIN")


async def recipient_invitation(db, user, proof):
    key = digest(proof.token) if proof.token else None
    if proof.invitation_id:
        invite = await db.get(Invitation, proof.invitation_id)
    else:
        invite = await db.scalar(select(Invitation).where(Invitation.token_digest == key))
    if not invite:
        await deny(db, user.id, None, "invitation.redeem")
    workspace = await db.get(Workspace, invite.workspace_id, with_for_update=True)
    await db.refresh(invite)
    if (
        not workspace
        or workspace.deleted_at
        or (
            invite.token_digest != key
            if key
            else invite.email_delivery not in {"NOT_REQUESTED", "SENT"}
        )
        or (
            invite.recipient_id != user.id
            if invite.email_delivery == "NOT_REQUESTED"
            else (
                not can_send_workspace_email(user)
                or invite.email != user.email
                or (invite.recipient_id is not None and invite.recipient_id != user.id)
            )
        )
    ):
        await deny(db, user.id, invite.workspace_id, "invitation.redeem")
    if effective_status(invite) == "EXPIRED":
        await expire_invitations(db, workspace.id)
        await db.commit()
        raise HTTPException(410, "This invitation has expired")
    if invite.status == "PENDING" and invite.email_delivery in (None, "PENDING"):
        raise HTTPException(409, "Invitation delivery is still being recorded. Try again shortly")
    redeemable = invite.status == "SENT" or (
        invite.status == "PENDING"
        and (
            invite.email_delivery in ("SENT", "NOT_REQUESTED")
            or (key and invite.email_delivery == "UNCERTAIN")
        )
    )
    if not redeemable or not await issuer_can_invite(db, invite, workspace):
        await deny(db, user.id, invite.workspace_id, "invitation.redeem")
    return workspace, invite


@router.post("/invitations/preview", dependencies=write)
async def preview_invitation(data: InviteProof, request: Request, db: DB, auth: Auth):
    await limit(request, "invitation-redeem", 30)
    user, _ = await lock_account(db, auth)
    workspace, invite = await recipient_invitation(db, user, data)
    names = []
    if invite.scope != "WORKSPACE":
        access = await authorize(
            db, workspace.id, invite.inviter_id, operation="invitation.preview", minimum="ADMIN",
        )
        ids = await target_ids(db, invite.id)
        await check_targets(db, access, invite.scope, ids, "invitation.target")
        resources = access.projects if invite.scope == "PROJECT" else access.workflows
        names = [resources[resource_id][0].name for resource_id in ids]
    return {
        "targets": names,
        "workspace_name": workspace.name,
        "inviter_name": await db.scalar(select(User.name).where(User.id == invite.inviter_id)),
        "email_invitation": invite.email_delivery != "NOT_REQUESTED",
        "role": invite.role,
        "scope": invite.scope,
        "expires_at": invite.expires_at,
    }


@router.post("/invitations/decision", dependencies=write)
async def decide_invitation(data: InviteDecision, request: Request, db: DB, auth: Auth):
    await limit(request, "invitation-redeem", 30)
    user, _ = await lock_account(db, auth)
    workspace, invite = await recipient_invitation(db, user, data)
    member = await db.get(WorkspaceMember, (workspace.id, user.id))
    if member and member.revoked_at and invite.created_at <= member.revoked_at:
        await deny(db, user.id, workspace.id, "invitation.redeem")
    if data.decision == "ACCEPT" and workspace.owner_id != user.id:
        access = await authorize(
            db,
            workspace.id,
            invite.inviter_id,
            operation="invitation.target",
            write=True,
            minimum="ADMIN",
        )
        ids = await target_ids(db, invite.id)
        await check_targets(db, access, invite.scope, ids, "invitation.target")
        if not member:
            member = WorkspaceMember(workspace_id=workspace.id, user_id=user.id)
            db.add(member)
            await db.flush()
        member.revoked_at = None
        if invite.scope == "WORKSPACE":
            member.role = stronger(member.role, invite.role)
        else:
            if invite.scope == "PROJECT":
                await enforce_project_limit(db, member, ids)
                grants = await project_permissions(db, workspace.id, user.id)
            else:
                grants = await workflow_permissions(db, workspace.id, user.id)
            for resource_id in ids:
                await set_grant(
                    db,
                    member,
                    invite.scope,
                    resource_id,
                    stronger(grants.get(resource_id), invite.role),
                )
    status = "ACCEPTED" if data.decision == "ACCEPT" else "DECLINED"
    invite.status, invite.token_digest, invite.updated_at = status, None, now()
    activity(db, workspace.id, user.id, "invitation." + status.lower(), invite.id, security=True)
    verified_actor = invite.email_delivery != "NOT_REQUESTED" and can_send_workspace_email(user)
    if not verified_actor:
        # The database trigger creates a notice when the decision is flushed.
        await db.flush()
        await db.execute(
            update(Notification)
            .where(
                Notification.kind == "invitation",
                Notification.resource_id == invite.id,
                Notification.email_state == "PENDING",
            )
            .values(email_state="DISABLED", email_due_at=None)
        )
    if status == "ACCEPTED" and invite.inviter_id and invite.email_delivery != "NOT_REQUESTED":
        await account_workspace_notice(
            db,
            invite.inviter_id,
            "invitation_accepted",
            "A recipient accepted your FlowEngine invitation.",
            workspace.id,
            allow_email=verified_actor,
        )
    await db.commit()
    return {"status": status, "workspace_id": workspace.id if status == "ACCEPTED" else None}
