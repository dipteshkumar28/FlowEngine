import base64
import hashlib
import hmac
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import EmailStr, TypeAdapter, ValidationError
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.redis import limit, redis
from app.core.security import (
    BROWSER,
    OAUTH,
    PREFIX,
    check_password,
    clear_cookie,
    decode_claims,
    digest,
    encode_claims,
    random_token,
    require_csrf,
    set_cookie,
)
from app.engine.values import WorkflowError
from app.integrations.google import google_identity
from app.models.account import DeviceSession, User, now
from app.models.workspace import Workspace
from app.schemas.accounts import Captcha, Payload, RawPassword
from app.services.accounts import (
    DB,
    Auth,
    clear_auth,
    device_auth,
    invalidate_action_tokens,
    lock_account,
    lock_user,
    retire_unverified_account,
    revoke,
    start_session,
)
from app.services.recovery import EMAIL_VERIFY, designated_demo_address, queue_account_link
from app.services.workspaces import add_personal

router = APIRouter(prefix="/auth/google", tags=["auth"])
REAUTH = PREFIX + "flow_reauth"


class Start(Payload):
    intent: Literal["login", "signup", "link", "reauth"] = "login"
    email: EmailStr | None = None
    captcha: Captcha = ""
    flowengine_password: RawPassword | None = None


@router.post("/start", dependencies=[Depends(require_csrf)])
async def start(data: Start, request: Request, response: Response, db: DB):
    if not settings.google_enabled:
        raise HTTPException(503, "Google sign-in is unavailable")
    await limit(request, "google")
    sid = ""
    if data.intent in {"link", "reauth"}:
        user, device = await device_auth(request, db)
        sid = str(device.id)
        if data.intent == "link":
            await limit(request, "google-link-password", 5, identity=str(user.id))
            if not await check_password(data.flowengine_password or "", user.password_hash):
                raise HTTPException(403, "Enter your current FlowEngine password to link Google")
    email = data.email.casefold() if data.intent == "signup" and data.email else ""
    return {"url": await oauth_url(request, response, data.intent, sid=sid, email=email)}


async def oauth_url(
    request: Request, response: Response, intent: str, *, sid: str = "", email: str = ""
) -> str:
    state, verifier, nonce = random_token(), random_token(), random_token()
    try:
        await redis.set(f"flowengine:oauth:{digest(state)}", "1", ex=600)
    except RedisError as exc:
        raise HTTPException(503, "Google sign-in is temporarily unavailable") from exc
    set_cookie(
        response,
        OAUTH,
        encode_claims(
            "oauth",
            600,
            state=state,
            verifier=verifier,
            nonce=nonce,
            sid=sid,
            intent=intent,
            email=email,
            browser=digest(request.cookies[BROWSER]),
        ),
        600,
    )
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    params = urlencode(
        {
            "client_id": settings.google_client_id,
            "redirect_uri": settings.google_redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"


class Unlink(Payload):
    flowengine_password: RawPassword


@router.post("/unlink", dependencies=[Depends(require_csrf)], status_code=204)
async def unlink(data: Unlink, request: Request, response: Response, db: DB, auth: Auth):
    user, _ = await lock_account(db, auth)
    await limit(request, "google-unlink-password", 5, identity=str(user.id))
    if not user.google_sub:
        raise HTTPException(409, "This account has no linked Google sign-in")
    if not user.password_hash:
        raise HTTPException(409, "Set a FlowEngine password before unlinking Google")
    if not await check_password(data.flowengine_password, user.password_hash):
        raise HTTPException(403, "Enter your current FlowEngine password to unlink Google")
    company = await db.scalar(
        select(Workspace.id)
        .where(
            Workspace.owner_id == user.id,
            Workspace.kind == "COMPANY",
            Workspace.deleted_at.is_(None),
        )
        .limit(1)
    )
    if company:
        raise HTTPException(
            409, "Transfer ownership of your company workspaces before unlinking Google"
        )
    user.google_sub = None
    user.google_verified_email = None
    await invalidate_action_tokens(db, user)
    await revoke(db, user)
    await db.commit()
    clear_auth(response)
    clear_cookie(response, REAUTH)


@router.get("/callback")
async def callback(
    request: Request,
    db: DB,
    state: str = Query(default="", max_length=128),
    code: str = Query(default="", max_length=4096),
):
    frontend = settings.frontend_origin
    flow = decode_claims(request.cookies.get(OAUTH, ""), "oauth")
    intent = flow.get("intent")
    destination = {"link": "/settings", "reauth": "/settings", "signup": "/signup"}.get(
        intent, "/login"
    )
    location = f"{frontend}{destination}?google=failed"
    failure = RedirectResponse(location, 303)
    clear_cookie(failure, OAUTH)
    if (
        intent not in {"login", "signup", "link", "reauth"}
        or not state
        or not state.isascii()
        or not hmac.compare_digest(flow["state"], state)
    ):
        return failure
    if flow["browser"] != digest(request.cookies.get(BROWSER, "")):
        return failure
    try:
        await limit(request, "google-callback", 20)
        if not await redis.getdel(f"flowengine:oauth:{digest(state)}") or not code:
            return failure
        claims = await google_identity(code, flow["verifier"], flow["nonce"])
        email = TypeAdapter(EmailStr).validate_python(claims["email"]).casefold()
        if intent == "signup" and flow.get("email") and flow["email"] != email:
            failure.headers["location"] = f"{frontend}/signup?google=email_mismatch"
            return failure
        authoritative = claims.get("email_verified") is True and (
            email.endswith("@gmail.com") or bool(claims.get("hd"))
        )
        sub = claims["sub"]
        if not isinstance(sub, str) or not 1 <= len(sub) <= 255:
            return failure
        result = RedirectResponse(f"{frontend}/dashboard", 303)
        clear_cookie(result, OAUTH)
        if intent in {"link", "reauth"}:
            _, current = await device_auth(request, db)
            if current.id != UUID(flow["sid"]):
                return failure
            user = await lock_user(db, current.user_id)
            device = await db.get(
                DeviceSession, current.id, with_for_update=True, populate_existing=True
            )
            if not user or not device or device.revoked_at or device.expires_at <= now():
                return failure
            status = "linked"
            if intent == "reauth":
                if user.google_sub != sub:
                    return failure
                status = "confirmed"
                set_cookie(result, REAUTH, encode_claims("reauth", 300, sid=str(device.id)), 300)
            else:
                if (
                    user.is_demo
                    or designated_demo_address(user.email)
                    or not authoritative
                    or user.email != email
                    or user.google_sub not in {None, sub}
                ):
                    return failure
                await invalidate_action_tokens(db, user)
                user.google_sub = sub
                user.verified = True
                user.email_verification_pending = False
                user.google_verified_email = email
            await db.commit()
            result.headers["location"] = f"{frontend}/settings?google={status}"
            return result
        user = await db.scalar(select(User).where(User.google_sub == sub).with_for_update())
        if not user:
            if not authoritative:
                failure.headers["location"] = f"{frontend}/signup?google=unsupported_email"
                return failure
            existing = await db.scalar(select(User).where(User.email == email).with_for_update())
            if designated_demo_address(email) or (existing and existing.is_demo):
                return failure
            if existing:
                if existing.verified or existing.google_sub:
                    failure.headers["location"] = f"{frontend}/login?google=link_required"
                    return failure
            if not settings.transactional_gmail_enabled:
                failure.headers["location"] = f"{frontend}/signup?google=email_unavailable"
                return failure
            if existing:
                await retire_unverified_account(db, existing)
            name = str(claims.get("given_name") or claims.get("name") or "").strip()[:100]
            user = User(
                name=name or email.split("@")[0][:100],
                email=email,
                google_sub=sub,
                email_verification_pending=True,
            )
            db.add(user)
            await db.flush()
            add_personal(db, user.id)
            try:
                queue_account_link(db, user, EMAIL_VERIFY)
            except WorkflowError:
                failure.headers["location"] = f"{frontend}/signup?google=email_unavailable"
                return failure
            await db.commit()
            result.headers["location"] = f"{frontend}/login?google=check_email"
            return result
        elif user.email_verification_pending and not user.verified:
            if not authoritative or email != user.email:
                return failure
            result.headers["location"] = f"{frontend}/login?google=check_email"
            return result
        elif authoritative and email == user.email:
            user.verified = True
            user.email_verification_pending = False
            user.google_verified_email = email
        else:
            user.google_verified_email = None
        await start_session(db, user, request, result)
        return result
    except (HTTPException, RedisError, IntegrityError, ValidationError, KeyError):
        return failure
