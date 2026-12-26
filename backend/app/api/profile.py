from uuid import UUID, uuid4

import pyvips
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select, update
from starlette.concurrency import run_in_threadpool

from app.api.google import REAUTH
from app.core.redis import limit
from app.core.security import (
    check_password,
    clear_cookie,
    decode_claims,
    hash_password,
    require_csrf,
)
from app.email.delivery import email_delivery_state
from app.email.transactional import enqueue_mail
from app.models.account import ActionToken, DeviceSession, User, now
from app.schemas.accounts import (
    AccountDeletion,
    AvatarUpdate,
    EmailChange,
    PasswordChange,
    Preferences,
    ProfileUpdate,
    RecoveryKeyRequest,
)
from app.services.accounts import (
    DB,
    Auth,
    account,
    account_notice,
    clear_auth,
    invalidate_action_tokens,
    issue_email_change,
    lock_account,
    revoke,
)
from app.services.recovery import (
    ACCOUNT_KEY,
    DEMO_KEY,
    RECOVERY_KEYS,
    designated_demo_address,
    disposable_demo_user,
    local_recovery_request,
    make_email_token,
    password_recovery_user,
    verified_mailbox,
)
from app.services.workspaces import prepare_account_deletion

router = APIRouter(tags=["account"])
write = [Depends(require_csrf)]
MAX_IMAGE = 2 * 1024 * 1024


async def confirm_identity(
    request: Request, user: User, device: DeviceSession, password: str | None
):
    if user.password_hash and password and await check_password(password, user.password_hash):
        return
    grant = decode_claims(request.cookies.get(REAUTH, ""), "reauth")
    if user.google_sub and grant.get("sid") == str(device.id):
        return
    raise HTTPException(403, "Confirm your identity with your password or linked Google account")


@router.patch("/profile", dependencies=write)
async def update_profile(data: ProfileUpdate, db: DB, auth: Auth):
    user, _ = await lock_account(db, auth)
    user.name = data.name
    await db.commit()
    return account(user)


@router.put("/profile/preferences", dependencies=write)
async def preferences(data: Preferences, db: DB, auth: Auth):
    user, _ = await lock_account(db, auth)
    user.theme = data.theme
    user.notify_security = data.notify_security
    user.notify_product = data.notify_product
    await db.commit()
    return account(user)


@router.post("/profile/email", dependencies=write, status_code=202)
async def request_email_change(
    data: EmailChange, request: Request, response: Response, db: DB, auth: Auth
):
    await limit(request, "change-email", 5, identity=str(auth[0].id))
    user, device = await lock_account(db, auth)
    await confirm_identity(request, user, device, data.password)
    if email_delivery_state() == "disabled":
        raise HTTPException(503, "System email delivery is currently unavailable")
    email = data.email.casefold()
    if designated_demo_address(email):
        raise HTTPException(409, "Choose a real email address for verification.")
    if await db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "This email is already in use")
    await issue_email_change(db, user, email)
    clear_cookie(response, REAUTH)
    return {"message": "Check your new inbox to confirm the address."}


@router.put("/profile/avatar/preset", dependencies=write)
async def avatar_preset(data: AvatarUpdate, db: DB, auth: Auth):
    user, _ = await lock_account(db, auth)
    user.avatar_preset = data.preset
    user.avatar_image = None
    user.avatar_version = None
    await db.commit()
    return account(user)


def clean_image(raw: bytes):
    try:
        # Select a decoder explicitly so untrusted uploads cannot select other loaders.
        if raw.startswith(b"\xff\xd8\xff"):
            image = pyvips.Image.jpegload_buffer(raw, fail_on="truncated")
        elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
            image = pyvips.Image.pngload_buffer(raw, fail_on="truncated")
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            image = pyvips.Image.webpload_buffer(raw, fail_on="truncated")
        else:
            raise ValueError("Unsupported image format")
        if image.width * image.height > 16_000_000:
            raise ValueError("Image is too large")
        image = image.autorot().colourspace("srgb")
        if image.hasalpha():
            image = image.extract_band(0, n=3)
        # Decode the bounded input before cropping so errors outside the crop are detected.
        image = image.copy_memory()
        side = min(image.width, image.height)
        image = image.crop((image.width - side) // 2, (image.height - side) // 2, side, side)
        image = image.thumbnail_image(256, height=256, size="both")
        return image.webpsave_buffer(Q=85, keep="none")
    except (pyvips.Error, ValueError) as exc:
        raise HTTPException(400, "Choose a valid PNG, JPEG or WebP image") from exc


@router.put("/profile/avatar/image", dependencies=write)
async def upload_avatar(request: Request, db: DB, auth: Auth):
    await limit(request, "upload-avatar", 20, identity=str(auth[0].id))
    if request.headers.get("content-type") not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(415, "Choose a PNG, JPEG or WebP image")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_IMAGE:
            raise HTTPException(413, "The cropped image exceeds 2 MB")
        raw.extend(chunk)
    image = await run_in_threadpool(clean_image, bytes(raw))
    user, _ = await lock_account(db, auth)
    user.avatar_image = image
    user.avatar_preset = None
    user.avatar_version = uuid4()
    await db.commit()
    return account(user)


@router.get("/profile/avatar/image")
async def avatar_image(auth: Auth):
    if not auth[0].avatar_image:
        raise HTTPException(404, "No uploaded profile image")
    return Response(auth[0].avatar_image, media_type="image/webp")


@router.post("/profile/password", dependencies=write)
async def change_password(
    data: PasswordChange, request: Request, response: Response, db: DB, auth: Auth
):
    await limit(request, "change-password", 5, identity=str(auth[0].id))
    user, device = await lock_account(db, auth)
    await confirm_identity(request, user, device, data.current_password)
    user.password_hash = await hash_password(data.password)
    await invalidate_action_tokens(db, user)
    await db.execute(
        update(ActionToken)
        .where(
            ActionToken.user_id == user.id,
            ActionToken.used_at.is_(None),
            ActionToken.purpose.in_(["reset", "change_email"]),
        )
        .values(used_at=now())
    )
    await revoke(db, user, keep=device.id)
    await account_notice(db, user, "password_changed")
    demo = disposable_demo_user(user)
    if demo or (verified_mailbox(user) and user.notify_security):
        enqueue_mail(
            db,
            user.email,
            "password_changed",
            "FlowEngine password changed",
            "Your FlowEngine password was changed.",
            simulated=demo,
        )
    await db.commit()
    clear_cookie(response, REAUTH)
    return {"message": "Password changed. Other devices were signed out."}


@router.post("/profile/demo-recovery-key", dependencies=write)
@router.post("/profile/recovery-key", dependencies=write)
async def recovery_key(data: RecoveryKeyRequest, request: Request, db: DB, auth: Auth):
    await limit(request, "recovery-key-enrollment", 5, identity=str(auth[0].id))
    user, _ = await lock_account(db, auth)
    if not local_recovery_request(request) or not password_recovery_user(user):
        raise HTTPException(404, "Not found")
    if not await check_password(data.password, user.password_hash):
        raise HTTPException(403, "Enter your current password to generate a recovery key")
    await db.execute(
        update(ActionToken)
        .where(
            ActionToken.user_id == user.id,
            ActionToken.purpose.in_(RECOVERY_KEYS),
            ActionToken.used_at.is_(None),
        )
        .values(used_at=now())
    )
    purpose = DEMO_KEY if disposable_demo_user(user) else ACCOUNT_KEY
    secret, _ = make_email_token(db, user, purpose, 30 * 24 * 60)
    await db.commit()
    return {"key": secret}


@router.get("/auth/sessions")
async def sessions(db: DB, auth: Auth):
    user, current = auth
    devices = await db.scalars(
        select(DeviceSession)
        .where(
            DeviceSession.user_id == user.id,
            DeviceSession.revoked_at.is_(None),
            DeviceSession.expires_at > now(),
        )
        .order_by(DeviceSession.last_seen_at.desc())
    )
    return [
        {
            "id": device.id,
            "current": device.id == current.id,
            "created_at": device.created_at,
            "last_seen_at": device.last_seen_at,
            "user_agent": device.user_agent,
            "ip": device.ip,
        }
        for device in devices
    ]


@router.delete("/auth/sessions/{session_id}", dependencies=write, status_code=204)
async def logout_device(session_id: UUID, response: Response, db: DB, auth: Auth):
    user, current = await lock_account(db, auth)
    target = await db.get(DeviceSession, session_id, with_for_update=True)
    if not target or target.user_id != user.id:
        raise HTTPException(404, "Device session not found")
    target.revoked_at = target.revoked_at or now()
    await db.commit()
    if target.id == current.id:
        clear_auth(response)


@router.delete("/profile", dependencies=write, status_code=204)
async def delete_account(
    data: AccountDeletion, request: Request, response: Response, db: DB, auth: Auth
):
    await limit(request, "delete-account", 5, identity=str(auth[0].id))
    user, device = await lock_account(db, auth)
    await confirm_identity(request, user, device, data.password)
    await prepare_account_deletion(db, user.id)
    demo = disposable_demo_user(user)
    if demo or verified_mailbox(user):
        enqueue_mail(
            db,
            user.email,
            "account_deleted",
            "FlowEngine account deleted",
            "Your FlowEngine account was deleted.",
            simulated=demo,
        )
    await db.delete(user)
    await db.commit()
    clear_cookie(response, REAUTH)
    clear_auth(response)
