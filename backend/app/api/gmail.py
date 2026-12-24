import base64
import hashlib
import json
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import EmailStr, TypeAdapter, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select

from app.api.editor import write
from app.core.config import settings
from app.core.redis import limit, redis
from app.core.security import BROWSER, digest, random_token
from app.engine.values import WorkflowError
from app.integrations.gmail import (
    SEND_SCOPE,
    GmailSettings,
    exchange_identity,
    refresh_value,
    revoke_refresh,
    save_refresh,
)
from app.models.account import DeviceSession, User, now
from app.models.gmail import GmailAccount, GmailDelivery
from app.services.accounts import DB, Auth, lock_user, require_google
from app.services.vault import keyring

router = APIRouter(prefix="/gmail", tags=["gmail"])


@router.get("")
async def status(db: DB, auth: Auth):
    mail = await db.get(GmailAccount, auth[0].id)
    connected = bool(mail and mail.revoked_at is None and mail.email == auth[0].email)
    return {
        "enabled": GmailSettings().enabled,
        "connected": connected,
        "email": mail.email if connected else None,
    }


@router.post("/authorize", dependencies=write)
async def start(request: Request, auth: Auth):
    user, device = auth
    require_google(user)
    config = GmailSettings()
    if not config.enabled:
        raise HTTPException(503, "Gmail authorization is unavailable")
    keyring()
    await limit(request, "gmail-connect")
    state, verifier, nonce = random_token(), random_token(), random_token()
    scoped = {
        "user": str(user.id),
        "device": str(device.id),
        "browser": digest(request.cookies.get(BROWSER, "")),
        "nonce": nonce,
        "verifier": verifier,
    }
    try:
        await redis.set(f"flowengine:gmail-state:{digest(state)}", json.dumps(scoped), ex=600)
    except RedisError as exc:
        raise HTTPException(503, "Gmail authorization is temporarily unavailable") from exc
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    params = urlencode(
        {
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "response_type": "code",
            "scope": f"openid email {SEND_SCOPE}",
            "access_type": "offline",
            "prompt": "consent",
            "login_hint": user.email,
            "state": state,
            "nonce": nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )
    return {"url": f"https://accounts.google.com/o/oauth2/v2/auth?{params}"}


@router.get("/callback")
async def callback(
    request: Request,
    db: DB,
    state: str = Query(default="", max_length=128),
    code: str = Query(default="", max_length=4096),
):
    destination = settings.frontend_origin + "/settings?gmail="
    failure = RedirectResponse(destination + "failed", 303)
    config = GmailSettings()
    if not config.enabled or not state.isascii() or not state:
        return failure
    try:
        await limit(request, "gmail-callback", 20)
        raw = await redis.getdel(f"flowengine:gmail-state:{digest(state)}")
        if not raw or not code:
            return failure
        scoped = json.loads(raw)
        if scoped["browser"] != digest(request.cookies.get(BROWSER, "")):
            return failure
        user_id, device_id = UUID(scoped["user"]), UUID(scoped["device"])
        claims, refresh = await exchange_identity(config, code, scoped["verifier"], scoped["nonce"])
        address = TypeAdapter(EmailStr).validate_python(claims["email"]).casefold()
        user = await lock_user(db, user_id)
        session = await db.get(DeviceSession, device_id, with_for_update=True)
        subject = claims["sub"]
        if (
            user is None
            or session is None
            or session.user_id != user_id
            or session.revoked_at
            or session.expires_at <= now()
            or not user.trusted_google
            or address != user.email
            or not isinstance(subject, str)
            or not 1 <= len(subject) <= 255
        ):
            return failure
        mail = await db.get(GmailAccount, user_id, with_for_update=True)
        if mail is None:
            mail = GmailAccount(user_id=user_id)
            db.add(mail)
        mail.email, mail.google_sub = address, subject
        save_refresh(mail, refresh)
        mail.connected_at, mail.revoked_at = now(), None
        await db.commit()
        return RedirectResponse(destination + "connected", 303)
    except (
        httpx.HTTPError,
        jwt.PyJWTError,
        KeyError,
        StopIteration,
        TypeError,
        ValueError,
        ValidationError,
        RedisError,
        HTTPException,
    ):
        return failure


@router.delete("", dependencies=write)
async def disconnect(db: DB, auth: Auth):
    mail = await db.get(GmailAccount, auth[0].id, with_for_update=True)
    if not mail or mail.revoked_at:
        return {"connected": False}
    try:
        token = refresh_value(mail)
    except WorkflowError:
        token = None
    mail.revoked_at = now()
    mail.encrypted_refresh = b""
    await db.commit()
    revoked = False
    if token:
        try:
            revoked = await revoke_refresh(token)
        except httpx.HTTPError:
            pass
    return {"connected": False, "provider_revoked": revoked}


@router.get("/deliveries")
async def deliveries(db: DB, auth: Auth):
    rows = await db.scalars(
        select(GmailDelivery)
        .where(
            GmailDelivery.user_id == auth[0].id,
        )
        .order_by(GmailDelivery.created_at.desc())
        .limit(100)
    )
    return [
        {
            key: getattr(row, key)
            for key in (
                "id",
                "recipient",
                "purpose",
                "state",
                "attempts",
                "provider_id",
                "created_at",
            )
        }
        for row in rows
    ]


async def connected_account(db, user_id):
    user = await db.get(User, user_id)
    mail = await db.get(GmailAccount, user_id, with_for_update=True)
    if (
        not user
        or not user.trusted_google
        or not mail
        or mail.revoked_at
        or mail.email != user.email
    ):
        raise WorkflowError("Connect Gmail using your verified FlowEngine email")
    return mail
