from datetime import timedelta
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.redis import clean_agent, client_ip
from app.core.security import (
    ACCESS,
    ACCESS_AGE,
    REFRESH,
    SESSION_AGE,
    clear_cookie,
    digest,
    encode_claims,
    random_token,
    session_id,
    set_cookie,
)
from app.db.session import database
from app.email.delivery import send_email
from app.email.transactional import enqueue_mail
from app.models.account import ActionToken, DeviceSession, RefreshToken, User, now
from app.models.monitoring import NotificationPreference
from app.schemas.accounts import Account

DB = Annotated[AsyncSession, Depends(database)]
GOOGLE_REQUIRED = "A verified Google account is required for this action."


def account(user: User):
    return Account(
        id=user.id,
        name=user.name,
        email=user.email,
        verified=user.verified,
        is_demo=user.is_demo,
        email_verification_pending=user.email_verification_pending,
        can_collaborate=True,
        can_create_company_workspace=True,
        transactional_email_available=settings.transactional_gmail_enabled,
        theme=user.theme,
        avatar_preset=user.avatar_preset,
        avatar_version=user.avatar_version,
        notify_security=user.notify_security,
        notify_product=user.notify_product,
        has_password=bool(user.password_hash),
        google_linked=bool(user.google_sub),
        trusted_google=user.trusted_google,
    )


async def device_auth(request: Request, db: DB):
    try:
        sid = UUID(session_id(request))
    except ValueError as exc:
        raise HTTPException(401, "Sign in to continue") from exc
    row = (
        await db.execute(
            select(User, DeviceSession)
            .join(DeviceSession, User.id == DeviceSession.user_id)
            .where(
                DeviceSession.id == sid,
                DeviceSession.revoked_at.is_(None),
                DeviceSession.expires_at > now(),
            )
        )
    ).first()
    if not row:
        raise HTTPException(401, "This device session has ended")
    if request.scope["type"] == "http" and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        await db.execute(
            text("SELECT set_config('flowengine.actor_id', :actor, true)"),
            {"actor": str(row[0].id)},
        )
    return row[0], row[1]


Auth = Annotated[tuple[User, DeviceSession], Depends(device_auth)]


def require_google(user: User | None):
    if not user or not user.trusted_google:
        raise HTTPException(403, GOOGLE_REQUIRED)


def can_send_workspace_email(user: User | None) -> bool:
    return bool(user and user.verified and not user.is_demo and not user.email_verification_pending)


async def lock_user(db: DB, user_id: UUID):
    return await db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


async def lock_account(db: DB, auth: Auth):
    user, device = auth
    user = await lock_user(db, user.id)
    device = await db.get(DeviceSession, device.id, with_for_update=True, populate_existing=True)
    if not user or not device or device.revoked_at or device.expires_at <= now():
        raise HTTPException(401, "This device session has ended")
    return user, device


async def revoke(db: DB, user: User, keep: UUID | None = None):
    statement = update(DeviceSession).where(
        DeviceSession.user_id == user.id, DeviceSession.revoked_at.is_(None)
    )
    if keep:
        statement = statement.where(DeviceSession.id != keep)
    await db.execute(statement.values(revoked_at=now()))


async def invalidate_action_tokens(db: DB, user: User):
    await db.execute(
        update(ActionToken)
        .where(ActionToken.user_id == user.id, ActionToken.used_at.is_(None))
        .values(used_at=now())
    )


async def account_notice(db: DB, user: User, kind: str):
    await db.execute(select(func.flowengine_enqueue_notice(user.id, kind, None, None, None, False)))


async def retire_unverified_account(db: DB, user: User):
    """Release a claimed address without transferring the former holder's account."""
    if user.verified or user.google_sub:
        raise HTTPException(
            409, "This account must be recovered through its existing sign-in method"
        )
    user.email = f"{user.id}@retired.flowengine.invalid"
    user.password_hash = None
    await revoke(db, user)
    await invalidate_action_tokens(db, user)
    await db.flush()


def auth_cookies(response: Response, device: DeviceSession, raw: str):
    access = encode_claims("access", ACCESS_AGE, sid=str(device.id), sub=str(device.user_id))
    set_cookie(response, ACCESS, access, ACCESS_AGE)
    set_cookie(response, REFRESH, raw, max(1, int((device.expires_at - now()).total_seconds())))


def clear_auth(response: Response):
    clear_cookie(response, ACCESS)
    clear_cookie(response, REFRESH)


def rotate_token(db: DB, device: DeviceSession):
    raw = f"{device.id}.{random_token()}"
    db.add(RefreshToken(digest=digest(raw), session_id=device.id))
    return raw


async def start_session(db: DB, user: User, request: Request, response: Response):
    device = DeviceSession(
        user_id=user.id,
        ip=client_ip(request)[:64],
        user_agent=clean_agent(request),
        expires_at=now() + timedelta(seconds=SESSION_AGE),
    )
    if (
        settings.transactional_gmail_enabled
        and user.verified
        and not user.is_demo
        and user.notify_security
    ):
        known = await db.scalar(
            select(DeviceSession.id)
            .where(
                DeviceSession.user_id == user.id,
                DeviceSession.ip == device.ip,
                DeviceSession.user_agent == device.user_agent,
            )
            .limit(1)
        )
        preference = await db.get(NotificationPreference, (user.id, "security"))
        if not known and not (preference and preference.email):
            enqueue_mail(
                db,
                user.email,
                "new_device",
                "New sign-in to FlowEngine",
                "A new device signed in to your FlowEngine account.",
            )
    db.add(device)
    await db.flush()
    raw = rotate_token(db, device)
    await db.commit()
    auth_cookies(response, device, raw)


async def issue_email_change(db: DB, user: User, email: str):
    purpose = "change_email"
    token = random_token()
    fragment = {"token": token, "purpose": purpose}
    await db.execute(
        update(ActionToken)
        .where(
            ActionToken.user_id == user.id,
            ActionToken.purpose == purpose,
            ActionToken.used_at.is_(None),
        )
        .values(used_at=now())
    )
    db.add(
        ActionToken(
            digest=digest(token),
            user_id=user.id,
            purpose=purpose,
            target_email=email,
            expires_at=now() + timedelta(minutes=60),
        )
    )
    route = "confirm-email-change"
    subject = "Confirm your FlowEngine email change"
    body = f"{subject}\n\n{settings.frontend_origin}/{route}#{urlencode(fragment)}"
    if settings.transactional_gmail_enabled:
        enqueue_mail(
            db,
            email,
            purpose,
            subject,
            body,
            token_digest=digest(token),
            expires_at=now() + timedelta(minutes=60),
        )
        await db.commit()
        return
    await db.commit()
    await send_email(
        email,
        subject,
        body,
    )


async def use_email_token(db: DB, raw: str, purposes: set[str]):
    key = digest(raw)
    token = await db.get(ActionToken, key)
    if not token:
        raise HTTPException(400, "This link is invalid or expired")
    user = await lock_user(db, token.user_id)
    token = await db.get(ActionToken, key, with_for_update=True, populate_existing=True)
    if (
        not user
        or not token
        or token.used_at
        or token.expires_at <= now()
        or token.purpose not in purposes
    ):
        raise HTTPException(400, "This link is invalid or expired")
    if token.purpose != "change_email" and token.target_email != user.email:
        raise HTTPException(400, "This link is invalid or expired")
    token.used_at = now()
    return user, token
