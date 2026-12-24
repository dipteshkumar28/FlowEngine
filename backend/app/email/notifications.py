import asyncio
from datetime import timedelta

from sqlalchemy import select, update

from app.core.config import settings
from app.db.session import Session
from app.email.delivery import DeliveryUncertain, GmailSender, email_delivery_state
from app.email.transactional import deliver_transactional_pending
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.models.account import User, now
from app.models.monitoring import Notification, NotificationPreference
from app.queue.process import main

SUBJECTS = {
    "invitation": "Workspace invitation update",
    "assignment": "Workflow assigned to you",
    "approval": "Workflow approval update",
    "execution": "Workflow execution completed",
    "failure": "Workflow execution needs attention",
    "security": "Device session changed",
}


async def claim(identifier=None):
    moment = now()
    async with Session.begin() as db:
        await db.execute(
            update(Notification)
            .where(
                Notification.email_state == "SENDING",
                Notification.email_due_at < moment - timedelta(minutes=2),
                Notification.id == identifier if identifier is not None else True,
            )
            .values(email_state="UNCERTAIN")
        )
        await db.execute(
            update(Notification)
            .where(
                Notification.email_state == "PENDING",
                Notification.user_id.in_(select(User.id).where(User.is_demo.is_(True))),
                Notification.id == identifier if identifier is not None else True,
            )
            .values(email_state="SIMULATED")
        )
        if email_delivery_state() == "disabled":
            await db.execute(
                update(Notification)
                .where(
                    Notification.email_state == "PENDING",
                    Notification.id == identifier if identifier is not None else True,
                )
                .values(email_state="DISABLED")
            )
            return []
        rows = await db.execute(
            select(Notification, User.email, User.verified, NotificationPreference.email)
            .join(User, User.id == Notification.user_id)
            .outerjoin(
                NotificationPreference,
                (NotificationPreference.user_id == Notification.user_id)
                & (NotificationPreference.category == Notification.kind),
            )
            .where(
                Notification.email_state == "PENDING",
                Notification.email_due_at <= moment,
                Notification.id == identifier if identifier is not None else True,
            )
            .order_by(Notification.email_due_at, Notification.id)
            .limit(12)
            .with_for_update(of=Notification, skip_locked=True)
        )
        payloads = []
        for notice, address, verified, enabled in rows:
            if not verified or not enabled:
                notice.email_state = "DISABLED"
                continue
            notice.email_state = "SENDING"
            notice.email_attempts += 1
            notice.email_due_at = moment
            payloads.append((notice.id, address, notice.kind, notice.email_attempts))
        return payloads


async def deliver(identifier, address, kind, attempt):
    status = "SENT"
    subject = SUBJECTS.get(kind, "FlowEngine notification")
    try:
        await asyncio.wait_for(
            GmailSender().deliver(
                address,
                "FlowEngine: " + subject,
                f"{subject}. Sign in to review the notification.\n\n{settings.frontend_origin}/dashboard",
                identifier,
            ),
            12,
        )
    except RetryableWorkflowError:
        status = "PENDING" if attempt < 5 else "FAILED"
    except (DeliveryUncertain, TimeoutError):
        # Provider acceptance can be ambiguous after a lost response.
        status = "UNCERTAIN"
    except WorkflowError:
        status = "FAILED"
    async with Session.begin() as db:
        await db.execute(
            update(Notification)
            .where(Notification.id == identifier, Notification.email_state == "SENDING")
            .values(
                email_state=status,
                email_due_at=now() + timedelta(seconds=15 * 2 ** (attempt - 1))
                if status == "PENDING"
                else None,
            )
        )


async def deliver_pending(identifier=None):
    items = await claim(identifier)
    if items:
        await asyncio.gather(*(deliver(*item) for item in items))


async def drain():
    await deliver_transactional_pending()
    await deliver_pending()


if __name__ == "__main__":
    main(drain, interval=2, role="notifier")
