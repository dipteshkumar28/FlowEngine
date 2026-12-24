from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import settings
from app.core.redis import limit
from app.core.security import (
    BROWSER,
    check_password,
    clear_cookie,
    csrf_session,
    csrf_token,
    digest,
    hash_password,
    random_token,
    refresh_parts,
    require_csrf,
    session_id,
    set_cookie,
)
from app.email.transactional import enqueue_mail
from app.integrations.google import verify_captcha
from app.models.account import DeviceSession, RefreshToken, User, now
from app.models.workspace import Invitation
from app.schemas.accounts import (
    EmailCheckRequest,
    PasswordLogin,
    ResetPassword,
    Signup,
    TokenRequest,
    VerifyRegistration,
)
from app.services.accounts import (
    DB,
    Auth,
    account,
    account_notice,
    auth_cookies,
    clear_auth,
    invalidate_action_tokens,
    lock_account,
    revoke,
    rotate_token,
    start_session,
    use_email_token,
)
from app.services.recovery import (
    DEMO_APPROVED,
    DEMO_KEY,
    EMAIL_APPROVED,
    EMAIL_LINK,
    EMAIL_VERIFY,
    RESET_COOKIE,
    TRUST_COOKIE,
    authorize_reset,
    complete_reset,
    designated_demo_address,
    disposable_demo_user,
    invalid_recovery,
    local_recovery_environment,
    local_recovery_request,
    password_recovery_user,
    queue_account_link,
    queue_requested_password_reset,
    revoke_recovery_devices,
    trust_recovery_browser,
    trusted_reset_purpose,
    verified_mailbox,
    verified_recovery_email,
)
from app.services.workspaces import add_personal, notify_invitation_recipient

router = APIRouter(prefix="/auth", tags=["auth"])
write = [Depends(require_csrf)]


@router.get("/csrf")
async def csrf(request: Request, response: Response, db: DB):
    browser = request.cookies.get(BROWSER) or random_token()
    set_cookie(response, BROWSER, browser, 30 * 86400)
    session = csrf_session(request)
    recovery_email = await verified_recovery_email(db, request)
    response.headers["Cache-Control"] = "no-store"
    return {
        "token": csrf_token(browser, session),
        "has_session": bool(session),
        "can_reset_password": bool(recovery_email),
        "recovery_email": recovery_email,
        "local_recovery_keys": local_recovery_request(request),
        "google_enabled": settings.google_enabled,
        "recaptcha_status": settings.captcha_status,
        "recaptcha_site_key": settings.recaptcha_site_key
        if settings.captcha_status == "ready"
        else "",
    }


@router.post("/signup", dependencies=write, status_code=201)
async def signup(data: Signup, request: Request, db: DB):
    await limit(request, "signup", 10)
    await verify_captcha(data.captcha)
    email = data.email.casefold()
    demo = designated_demo_address(email)
    if demo and data.confirmation is None:
        raise HTTPException(422, "Confirm your password")
    password = await hash_password(data.password)
    result_message = "Account created. Sign in to start exploring FlowEngine."
    verify_invited_email = False
    if data.invitation_token and not demo and settings.transactional_gmail_enabled:
        verify_invited_email = bool(await db.scalar(
            select(Invitation.id).where(
                Invitation.token_digest == digest(data.invitation_token),
                Invitation.email == email,
                Invitation.status.in_(("PENDING", "SENT")),
                Invitation.email_delivery.in_(("SENT", "UNCERTAIN")),
                Invitation.expires_at > now(),
            )
        ))
    # Reserve the address atomically. Existing accounts never accept signup credentials.
    result = await db.execute(
        insert(User)
        .values(
            name=data.name,
            email=email,
            password_hash=password,
            is_demo=demo,
            email_verification_pending=verify_invited_email,
        )
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    user_id = result.scalar_one_or_none()
    if not user_id:
        if settings.app_env == "production":
            return {"message": result_message}
        raise HTTPException(
            409, "This email is already registered. Sign in or recover your account."
        )
    add_personal(db, user_id)
    if verify_invited_email:
        user = await db.get(User, user_id)
        queue_account_link(db, user, EMAIL_VERIFY, invitation_token=data.invitation_token)
        result_message = "Account created. Check your email to verify your address before signing in."
    if demo:
        user = await db.get(User, user_id)
        await account_notice(db, user, "welcome")
        enqueue_mail(
            db,
            email,
            "welcome",
            "Welcome to FlowEngine",
            "Your demo account is ready.",
            simulated=True,
        )
        invitations = await db.scalars(
            select(Invitation).where(
                Invitation.email == email,
                Invitation.status == "PENDING",
                Invitation.email_delivery == "NOT_REQUESTED",
                Invitation.expires_at > now(),
            )
        )
        for invite in invitations:
            await notify_invitation_recipient(db, invite, in_app=True)
    await db.commit()
    return {"message": result_message}


@router.post("/verify-email", dependencies=write)
async def verify_email(data: VerifyRegistration, request: Request, db: DB):
    await limit(request, "verify-email", 20)
    user, _ = await use_email_token(db, data.token, {EMAIL_VERIFY})
    google_signup = bool(user.google_sub and not user.password_hash)
    if (
        user.is_demo
        or designated_demo_address(user.email)
        or user.verified
        or not user.email_verification_pending
        or (not google_signup and not await check_password(data.password or "", user.password_hash))
    ):
        raise invalid_recovery()
    user.verified, user.email_verification_pending = True, False
    if google_signup:
        user.google_verified_email = user.email
    await invalidate_action_tokens(db, user)
    await account_notice(db, user, "welcome")
    enqueue_mail(
        db,
        user.email,
        "welcome",
        "Welcome to FlowEngine",
        "Your email is verified. Sign in to get started.",
    )
    await db.commit()
    return {"message": "Email verified. You can sign in now."}


@router.post("/login", dependencies=write)
async def login(data: PasswordLogin, request: Request, response: Response, db: DB):
    await limit(request, "login-ip", 30)
    email = data.email.casefold()
    await limit(request, "login-email", 10, identity=email)
    await verify_captcha(data.captcha)
    user = await db.scalar(select(User).where(User.email == email).with_for_update())
    if not await check_password(data.password, user.password_hash if user else None):
        raise HTTPException(401, "Invalid email or password")
    if user.email_verification_pending and not user.verified:
        raise HTTPException(
            403, "Open the verification link from your signup email before signing in."
        )
    if user.is_demo and not local_recovery_environment():
        raise HTTPException(401, "Invalid email or password")
    if disposable_demo_user(user):
        user.is_demo = True
        trust_recovery_browser(db, user, request, response)
    await start_session(db, user, request, response)
    return account(user)


@router.post("/refresh", dependencies=write)
async def refresh(request: Request, response: Response, db: DB):
    await limit(request, "refresh", 120)

    def rejected(detail):
        result = JSONResponse({"detail": detail}, status_code=401)
        clear_auth(result)
        return result

    try:
        sid, key = refresh_parts(request)
    except HTTPException as exc:
        return rejected(exc.detail)
    device = await db.get(DeviceSession, sid, with_for_update=True)
    if not device or device.revoked_at or device.expires_at <= now():
        return rejected("This device session has ended")
    token = await db.get(RefreshToken, key)
    if not token or token.session_id != sid:
        return rejected("Invalid refresh token")
    if token.used_at:
        device.revoked_at = now()
        await db.commit()
        return rejected("Refresh token reuse ended this device session")
    token.used_at = now()
    device.last_seen_at = now()
    raw = rotate_token(db, device)
    await db.commit()
    auth_cookies(response, device, raw)
    return {"message": "Session refreshed"}


@router.get("/me")
async def me(auth: Auth):
    return account(auth[0])


@router.post("/logout", dependencies=write, status_code=204)
async def logout(request: Request, response: Response, db: DB):
    try:
        sid, key = refresh_parts(request)
    except HTTPException:
        sid, key = None, None
    access_sid = session_id(request)
    if sid is None and access_sid:
        sid = UUID(access_sid)
    if sid:
        device = await db.get(DeviceSession, sid, with_for_update=True)
        token = await db.get(RefreshToken, key) if device and key else None
        if device and (access_sid == str(sid) or (token and token.session_id == sid)):
            device.revoked_at = device.revoked_at or now()
            await db.commit()
    clear_auth(response)


@router.post("/confirm-email-change", dependencies=write)
async def confirm_email_change(data: TokenRequest, request: Request, db: DB, response: Response):
    await limit(request, "confirm-email-change", 30)
    user, token = await use_email_token(db, data.token, {"change_email"})
    occupied = await db.scalar(select(User.id).where(User.email == token.target_email))
    if occupied and occupied != user.id:
        raise HTTPException(409, "This email is already in use")
    user.email = token.target_email
    user.google_verified_email = None
    user.verified = True
    user.is_demo = False
    user.email_verification_pending = False
    await invalidate_action_tokens(db, user)
    await revoke(db, user)
    await db.commit()
    clear_auth(response)
    return {"message": "Email address updated. Sign in with your new address."}


@router.post("/forgot-password", dependencies=write)
async def request_password_reset(
    data: EmailCheckRequest, request: Request, response: Response, db: DB, tasks: BackgroundTasks
):
    await limit(request, "recovery-ip", 15)
    await limit(request, "recovery-email", 5, identity=data.email)
    await verify_captcha(data.captcha)
    message = "If the address is eligible, check your email for a password reset link."
    development = settings.app_env == "development"
    if not local_recovery_request(request):
        clear_cookie(response, RESET_COOKIE)
        tasks.add_task(queue_requested_password_reset, data.email)
        return {"message": message}
    user = await db.scalar(select(User).where(User.email == data.email).with_for_update())
    if user is None and development:
        result = JSONResponse({"detail": "Email does not exist"}, status_code=404)
        clear_cookie(result, RESET_COOKIE)
        return result
    if disposable_demo_user(user):
        if await trusted_reset_purpose(db, user, request) == DEMO_APPROVED:
            await authorize_reset(db, user, request, response, purpose=DEMO_APPROVED)
            return {"reset_ready": True}
        clear_cookie(response, RESET_COOKIE)
        return {"demo_key_required": True}
    clear_cookie(response, RESET_COOKIE)
    if user and password_recovery_user(user):
        return {"recovery_key_required": True}
    verified = user is not None and verified_mailbox(user)
    mail_enabled = settings.transactional_gmail_enabled
    if verified and mail_enabled:
        queue_account_link(db, user, EMAIL_LINK)
        await db.commit()
    if development:
        if not verified:
            return {"message": "This address is unverified. Email recovery is unavailable."}
        account_type = "Verified Google account" if user.trusted_google else "Verified email address"
        delivery = "Reset email queued. Check your inbox." if mail_enabled else "Reset email is unavailable."
        message = f"{account_type}. {delivery}"
    return {"message": message}


@router.post("/reset-password/verify", dependencies=write)
async def verify_reset_link(data: TokenRequest, request: Request, response: Response, db: DB):
    await limit(request, "reset-verify", 20)
    purposes = {EMAIL_LINK, DEMO_KEY} if local_recovery_request(request) else {EMAIL_LINK}
    user, grant = await use_email_token(db, data.token, purposes)
    if grant.purpose == DEMO_KEY and disposable_demo_user(user):
        purpose = DEMO_APPROVED
    elif grant.purpose == EMAIL_LINK and verified_mailbox(user):
        purpose = EMAIL_APPROVED
    else:
        raise invalid_recovery()
    await authorize_reset(db, user, request, response, purpose=purpose)
    return {"reset_ready": True}


@router.post("/reset-password", dependencies=write)
async def reset_password(data: ResetPassword, request: Request, response: Response, db: DB):
    await limit(request, "recovery-reset", 15)
    if data.recovery_key and data.email:
        await limit(request, "recovery-key", 10, identity=data.email)
    await complete_reset(db, request, data.password, email=data.email, recovery_key=data.recovery_key)
    clear_auth(response)
    clear_cookie(response, RESET_COOKIE)
    clear_cookie(response, TRUST_COOKIE)
    return {"message": "Password reset successfully."}


@router.post("/sessions/logout-all", dependencies=write, status_code=204)
async def logout_all(response: Response, db: DB, auth: Auth):
    user, _ = await lock_account(db, auth)
    await revoke(db, user)
    await revoke_recovery_devices(db, user)
    await db.commit()
    clear_auth(response)
    clear_cookie(response, RESET_COOKIE)
    clear_cookie(response, TRUST_COOKIE)
