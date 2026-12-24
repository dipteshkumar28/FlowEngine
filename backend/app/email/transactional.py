"""Durable transactional emails drained by the existing notification worker."""

import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select, update

from app.core.config import settings
from app.db.session import Session
from app.email.delivery import DeliveryUncertain, GmailSender
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.models.account import ActionToken, now
from app.models.mail import TransactionalMail
from app.models.workspace import Invitation
from app.services.vault import decrypt_secret, encrypt_secret

logger = logging.getLogger("flowengine.mail")
MAX_ATTEMPTS = 5


def aad(row_id) -> bytes:
    return f"transactional-mail:{row_id}".encode()


def enqueue_mail(
    db,
    recipient,
    kind,
    subject,
    body,
    *,
    simulated=False,
    expires_at=None,
    token_digest=None,
    invitation_id=None,
):
    identifier = uuid4()
    state = (
        "SIMULATED"
        if simulated
        else "PENDING"
        if settings.transactional_gmail_enabled
        else "DISABLED"
    )
    payload = (
        encrypt_secret({"to": recipient, "subject": subject, "body": body}, aad(identifier))
        if state == "PENDING"
        else None
    )
    db.add(
        TransactionalMail(
            id=identifier,
            kind=kind,
            state=state,
            encrypted_message=payload,
            token_digest=token_digest,
            invitation_id=invitation_id,
            expires_at=expires_at or now() + timedelta(hours=24),
        )
    )
    return state


async def claim(invitation_id=None):
    moment = now()
    scope = TransactionalMail.invitation_id == invitation_id if invitation_id is not None else True
    async with Session.begin() as db:
        stale = await db.execute(
            update(TransactionalMail)
            .where(scope, TransactionalMail.state == "SENDING", TransactionalMail.due_at < moment)
            .values(state="UNCERTAIN", encrypted_message=None)
            .returning(TransactionalMail.invitation_id, TransactionalMail.token_digest)
        )
        for stale_invitation_id, token_digest in stale:
            await mark_invitation(db, stale_invitation_id, token_digest, "UNCERTAIN")
        rows = await db.scalars(
            select(TransactionalMail)
            .where(scope, TransactionalMail.state == "PENDING", TransactionalMail.due_at <= moment)
            .order_by(TransactionalMail.due_at, TransactionalMail.id)
            .limit(12)
            .with_for_update(skip_locked=True)
        )
        jobs = []
        for row in rows:
            if row.invitation_id:
                invite = await db.get(Invitation, row.invitation_id)
                active = (
                    invite
                    and invite.status == "PENDING"
                    and invite.token_digest == row.token_digest
                )
            elif row.token_digest:
                token = await db.get(ActionToken, row.token_digest)
                active = token and not token.used_at and token.expires_at > moment
            else:
                active = True
            if not active or row.expires_at <= moment:
                row.state, row.encrypted_message = "EXPIRED", None
                await mark_invitation(db, row.invitation_id, row.token_digest, "FAILED")
                continue
            if not settings.transactional_gmail_enabled:
                continue
            row.attempts += 1
            row.state, row.due_at = "SENDING", moment + timedelta(minutes=2)
            jobs.append(row)
        return jobs


async def mark_invitation(db, identifier, token_digest, state):
    if identifier:
        await db.execute(
            update(Invitation)
            .where(
                Invitation.id == identifier,
                Invitation.token_digest == token_digest,
                Invitation.status == "PENDING",
                Invitation.email_delivery == "PENDING",
            )
            .values(email_delivery=state, updated_at=now())
        )


async def deliver(row):
    provider_id = None
    try:
        payload = decrypt_secret(row.encrypted_message, aad(row.id))
        provider_id = await GmailSender().deliver(
            payload["to"], payload["subject"], payload["body"], row.id
        )
        state = "SENT"
    except RetryableWorkflowError:
        state = "PENDING" if row.attempts < MAX_ATTEMPTS else "FAILED"
    except DeliveryUncertain:
        state = "UNCERTAIN"
    except (WorkflowError, ValueError, KeyError):
        state = "FAILED"
    async with Session.begin() as db:
        values = {"state": state, "provider_id": provider_id}
        if state == "PENDING":
            values["due_at"] = now() + timedelta(seconds=15 * 2 ** (row.attempts - 1))
        else:
            values["encrypted_message"] = None
        result = await db.execute(
            update(TransactionalMail)
            .where(TransactionalMail.id == row.id, TransactionalMail.state == "SENDING")
            .values(**values)
        )
        if result.rowcount and state != "PENDING":
            await mark_invitation(db, row.invitation_id, row.token_digest, state)
    if state != "SENT":
        logger.warning(
            "transactional_mail_status", extra={"mail_id": str(row.id), "mail_state": state}
        )


async def deliver_transactional_pending(*, invitation_id=None):
    rows = await claim(invitation_id)
    if rows:
        await asyncio.gather(*(deliver(row) for row in rows))
