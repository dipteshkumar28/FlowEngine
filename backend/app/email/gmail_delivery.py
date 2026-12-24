import asyncio
from datetime import timedelta
from uuid import uuid5

import httpx
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select, update

from app.db.session import Session
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.integrations.gmail import (
    SEND,
    GmailSettings,
    RevokedGmail,
    message_payload,
    refresh_access,
    refresh_value,
    save_refresh,
)
from app.integrations.workflow_limits import integration_quota
from app.models.account import User, now
from app.models.gmail import GmailAccount, GmailDelivery
from app.models.workspace import Invitation
from app.services.workspaces import activity, notify_invitation_recipient

ADDRESS = TypeAdapter(EmailStr)


async def reserve(config, delivery_id, actor_id, execution_id, recipient, purpose):
    if not config.enabled:
        raise WorkflowError("Gmail sending is not configured")
    async with Session.begin() as db:
        user = await db.get(User, actor_id)
        account = await db.get(GmailAccount, actor_id, with_for_update=True)
        if (
            not user
            or not user.trusted_google
            or not account
            or account.revoked_at
            or account.email != user.email
        ):
            raise WorkflowError("Connect Gmail using your verified FlowEngine email")
        delivery = await db.get(GmailDelivery, delivery_id, with_for_update=True)
        if delivery:
            if delivery.state == "SENT":
                return delivery
            if delivery.state != "RETRY" or delivery.attempts >= 3:
                raise WorkflowError("Gmail delivery needs review before sending again")
            if delivery.updated_at > now() - timedelta(seconds=1):
                raise RetryableWorkflowError("Gmail delivery is cooling down")
            if delivery.recipient != recipient or delivery.user_id != actor_id:
                raise WorkflowError("Gmail delivery request has changed")
        else:
            delivery = GmailDelivery(
                id=delivery_id,
                user_id=actor_id,
                execution_id=execution_id,
                recipient=recipient,
                purpose=purpose,
                attempts=0,
            )
            db.add(delivery)
        encoded = account.encrypted_refresh
        token = refresh_value(account)
        delivery.attempts += 1
        delivery.state = "SENDING"
        return account.email, token, encoded


async def settle(delivery_id, state, provider_id=None):
    async with Session.begin() as db:
        delivery = await db.get(GmailDelivery, delivery_id, with_for_update=True)
        if delivery.state == "SENDING":
            delivery.state = state
            delivery.provider_id = provider_id


async def update_grant(actor_id, encrypted, *, token=None, revoked=False):
    async with Session.begin() as db:
        account = await db.get(GmailAccount, actor_id, with_for_update=True)
        if not account or account.encrypted_refresh != encrypted:
            return
        if revoked:
            account.revoked_at = now()
            account.encrypted_refresh = b""
        elif token:
            save_refresh(account, token)


async def deliver_gmail(delivery_id, actor_id, execution_id, recipient, subject, body, purpose):
    try:
        recipient = ADDRESS.validate_python(recipient).casefold()
        if (
            not isinstance(subject, str)
            or not 1 <= len(subject) <= 180
            or "\r" in subject
            or "\n" in subject
        ):
            raise ValueError
        if not isinstance(body, str) or not 1 <= len(body.encode()) <= 45_000:
            raise ValueError
    except (ValueError, ValidationError) as exc:
        raise WorkflowError("Provide a valid recipient, subject and message") from exc
    config = GmailSettings()
    await integration_quota("gmail-send", actor_id)
    reserved = await reserve(config, delivery_id, actor_id, execution_id, recipient, purpose)
    if isinstance(reserved, GmailDelivery):
        return {
            "delivery_id": str(reserved.id),
            "state": reserved.state,
            "provider_id": reserved.provider_id,
        }
    sender, refresh, encrypted = reserved
    attempted_send = False
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            access, replacement = await refresh_access(client, config, refresh)
            if replacement:
                await update_grant(actor_id, encrypted, token=replacement)
            attempted_send = True
            response = await client.post(
                SEND,
                headers={"Authorization": "Bearer " + access},
                json=message_payload(sender, recipient, subject, body, delivery_id),
            )
            if response.status_code == 429:
                raise RetryableWorkflowError("Gmail rejected the request due to its quota")
            if response.is_server_error:
                raise WorkflowError("Gmail delivery status is uncertain")
            if response.status_code in {401, 403}:
                await settle(delivery_id, "REJECTED")
                raise WorkflowError("Gmail rejected sending permission")
            if not response.is_success:
                await settle(delivery_id, "REJECTED")
                raise WorkflowError("Gmail rejected the message")
            provider_id = response.json().get("id")
            if not isinstance(provider_id, str) or not provider_id:
                raise WorkflowError("Gmail delivery status is uncertain")
            await settle(delivery_id, "SENT", provider_id[:150])
            return {
                "delivery_id": str(delivery_id),
                "state": "SENT",
                "provider_id": provider_id[:150],
            }
    except RevokedGmail:
        await update_grant(actor_id, encrypted, revoked=True)
        await settle(delivery_id, "REVOKED")
        raise
    except RetryableWorkflowError:
        await settle(delivery_id, "RETRY")
        raise
    except (httpx.HTTPError, ValueError) as exc:
        await settle(delivery_id, "UNCERTAIN" if attempted_send else "REJECTED")
        if isinstance(exc, WorkflowError):
            raise
        raise WorkflowError("Gmail delivery failed or has an uncertain status") from exc


async def send_notice(delivery_id, actor_id, recipient, subject, body, purpose):
    for attempt in range(2):
        try:
            return await deliver_gmail(
                delivery_id, actor_id, None, recipient, subject, body, purpose
            )
        except RetryableWorkflowError:
            if attempt:
                raise
            await asyncio.sleep(1.25)


async def reconcile_deliveries():
    async with Session.begin() as db:
        current = now()
        cutoff = current - timedelta(seconds=90)
        await db.execute(
            update(GmailDelivery)
            .where(
                GmailDelivery.state == "SENDING",
                GmailDelivery.updated_at <= cutoff,
            )
            .values(state="UNCERTAIN", updated_at=current)
        )
        matches = await db.execute(
            select(Invitation, GmailDelivery)
            .join(
                GmailDelivery,
                (GmailDelivery.recipient == Invitation.email)
                & (GmailDelivery.user_id == Invitation.inviter_id)
                & (GmailDelivery.created_at >= Invitation.updated_at),
            )
            .where(
                Invitation.status == "PENDING",
                Invitation.email_delivery.is_(None) | (Invitation.email_delivery == "PENDING"),
                Invitation.token_digest.is_not(None),
                GmailDelivery.purpose == "INVITATION",
                (GmailDelivery.state.in_(("SENT", "REJECTED", "REVOKED", "UNCERTAIN")))
                | ((GmailDelivery.state == "RETRY") & (GmailDelivery.updated_at <= cutoff)),
            )
            .order_by(GmailDelivery.updated_at.desc())
            .limit(100)
            .with_for_update(of=Invitation, skip_locked=True)
        )
        settled = set()
        for invite, delivery in matches:
            if invite.id in settled or delivery.id != uuid5(invite.id, invite.token_digest):
                continue
            status = "SENT" if delivery.state == "SENT" else "FAILED"
            invite.email_delivery, invite.updated_at = status, current
            if status == "SENT":
                await notify_invitation_recipient(db, invite)
            settled.add(invite.id)
            activity(
                db,
                invite.workspace_id,
                delivery.user_id,
                "invitation." + status.lower(),
                invite.id,
                security=status == "FAILED",
            )


class GmailRuntime:
    def __init__(self, node_id, mode, actor_id, execution_id=None):
        self.node_id = node_id
        self.mode = mode
        self.actor_id = actor_id
        self.execution_id = execution_id

    async def __call__(self, recipient, subject, body, purpose="AUTOMATION"):
        if self.mode == "TEST":
            return {"state": "MOCK", "recipient": recipient}
        key = uuid5(self.execution_id, "gmail:" + self.node_id)
        return await deliver_gmail(
            key, self.actor_id, self.execution_id, recipient, subject, body, purpose
        )
