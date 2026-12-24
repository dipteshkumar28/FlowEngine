import logging
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from fastapi import HTTPException, Request, Response
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.redis import client_ip
from app.core.security import (
    BROWSER,
    PREFIX,
    decode_claims,
    digest,
    encode_claims,
    hash_password,
    random_token,
    set_cookie,
)
from app.db.session import Session
from app.email.transactional import enqueue_mail
from app.engine.values import WorkflowError
from app.models.account import ActionToken, DeviceSession, RefreshToken, User, now
from app.services.accounts import account_notice, invalidate_action_tokens, revoke, use_email_token

RESET_COOKIE = PREFIX + "flow_reset"
TRUST_COOKIE = PREFIX + "flow_recovery_device"
RESET_AGE = 300
TRUST_AGE = 7 * 86400
DEMO_TRUST = "demo_recovery_device"
DEMO_APPROVED = "demo_device_reset"
EMAIL_LINK = "email_reset_link"
EMAIL_APPROVED = "email_verified_reset"
EMAIL_VERIFY = "registration_verify"
DEMO_KEY = "demo_recovery_key"
ACCOUNT_KEY = "account_recovery_key"
RECOVERY_KEYS = {DEMO_KEY, ACCOUNT_KEY}
RESET_PURPOSES = {EMAIL_APPROVED, DEMO_APPROVED}
logger = logging.getLogger("flowengine.mail")


def reset_proof(request: Request):
    claims = decode_claims(request.cookies.get(RESET_COOKIE, ""), "password-reset")
    browser = request.cookies.get(BROWSER)
    if browser and claims.get("browser") == digest(browser):
        return claims.get("token")
    return None


def local_recovery_environment() -> bool:
    return settings.app_env in {"development", "test"} and urlsplit(
        settings.frontend_origin
    ).hostname in {"localhost", "127.0.0.1", "::1"}


def local_recovery_request(request: Request) -> bool:
    return local_recovery_environment() and (
        settings.app_env == "test" or client_ip(request) in {"127.0.0.1", "::1"}
    )


def designated_demo_address(email: str) -> bool:
    return local_recovery_environment() and email in {
        part.strip().casefold() for part in settings.disposable_demo_emails.split(",")
    }


def disposable_demo_user(user):
    return bool(
        user
        and local_recovery_environment()
        and (user.is_demo or designated_demo_address(user.email))
        and not user.google_sub
        and user.password_hash
    )


def verified_mailbox(user: User) -> bool:
    return bool(user.verified and not user.is_demo and not designated_demo_address(user.email))


def password_recovery_user(user: User) -> bool:
    return bool(user.password_hash and not user.trusted_google and not user.email_verification_pending)


def make_email_token(db, user: User, purpose: str, minutes: int):
    token = random_token()
    record = ActionToken(
        digest=digest(token),
        user_id=user.id,
        purpose=purpose,
        target_email=user.email,
        expires_at=now() + timedelta(minutes=minutes),
    )
    db.add(record)
    return token, record


def queue_account_link(db, user: User, purpose: str, *, invitation_token=None):
    if purpose == EMAIL_VERIFY:
        route, subject, minutes = "verify-email", "Verify your FlowEngine email", 60
    else:
        route, subject, minutes = "reset-password", "Reset your FlowEngine password", 20
    token, record = make_email_token(db, user, purpose, minutes)
    fragment = {"token": token}
    if purpose == EMAIL_VERIFY and user.google_sub and not user.password_hash:
        fragment["method"] = "google"
    if purpose == EMAIL_VERIFY and invitation_token:
        fragment.update(invitation=invitation_token, accept="1")
    link = f"{settings.frontend_origin}/{route}#{urlencode(fragment)}"
    enqueue_mail(
        db,
        user.email,
        purpose,
        subject,
        f"{subject}. This link expires in {minutes} minutes.\n\n{link}",
        expires_at=record.expires_at,
        token_digest=record.digest,
    )


async def queue_requested_password_reset(email: str):
    if not settings.transactional_gmail_enabled:
        return
    try:
        async with Session.begin() as db:
            user = await db.scalar(select(User).where(User.email == email).with_for_update())
            if user and verified_mailbox(user):
                queue_account_link(db, user, EMAIL_LINK)
    except (SQLAlchemyError, WorkflowError):
        logger.warning("account_mail_enqueue_failed", extra={"mail_kind": EMAIL_LINK})


async def authorize_reset(db, user, request: Request, response: Response, *, purpose: str):
    token, _ = make_email_token(db, user, purpose, RESET_AGE // 60)
    await db.commit()
    cookie = encode_claims(
        "password-reset", RESET_AGE, token=token, browser=digest(request.cookies[BROWSER])
    )
    set_cookie(response, RESET_COOKIE, cookie, RESET_AGE)


def trust_recovery_browser(db, user: User, request: Request, response: Response):
    token = random_token()
    db.add(
        ActionToken(
            digest=digest(token),
            user_id=user.id,
            purpose=DEMO_TRUST,
            target_email=user.email,
            expires_at=now() + timedelta(seconds=TRUST_AGE),
        )
    )
    cookie = encode_claims(
        "recovery-device", TRUST_AGE, token=token, browser=digest(request.cookies[BROWSER])
    )
    set_cookie(response, TRUST_COOKIE, cookie, TRUST_AGE)


async def trusted_reset_purpose(db, user: User, request: Request) -> str | None:
    claims = decode_claims(request.cookies.get(TRUST_COOKIE, ""), "recovery-device")
    browser = request.cookies.get(BROWSER)
    if not browser or claims.get("browser") != digest(browser) or not claims.get("token"):
        return None
    grant = await db.get(ActionToken, digest(claims["token"]))
    if (
        not grant
        or grant.user_id != user.id
        or grant.target_email != user.email
        or grant.used_at
        or grant.expires_at <= now()
    ):
        return None
    if grant.purpose == DEMO_TRUST and disposable_demo_user(user):
        return DEMO_APPROVED
    return None


def eligible_for_reset(user: User, purpose: str) -> bool:
    if purpose == DEMO_APPROVED:
        return disposable_demo_user(user)
    return purpose == EMAIL_APPROVED and verified_mailbox(user)


async def verified_recovery_email(db, request: Request) -> str | None:
    proof = reset_proof(request)
    if not proof:
        return None
    result = await db.execute(
        select(ActionToken, User)
        .join(User, User.id == ActionToken.user_id)
        .where(
            ActionToken.digest == digest(proof),
            ActionToken.purpose.in_(RESET_PURPOSES),
            ActionToken.used_at.is_(None),
            ActionToken.expires_at > now(),
            ActionToken.target_email == User.email,
        )
    )
    match = result.one_or_none()
    if match:
        grant, user = match
        if eligible_for_reset(user, grant.purpose):
            return user.email
    return None


async def complete_reset(
    db, request: Request, password: str, *, email: str | None = None, recovery_key: str | None = None
) -> User:
    if recovery_key:
        if not local_recovery_request(request):
            raise invalid_recovery()
        user, grant = await use_email_token(db, recovery_key, RECOVERY_KEYS)
        if (
            user.email != email
            or not password_recovery_user(user)
            or (grant.purpose == DEMO_KEY and not disposable_demo_user(user))
        ):
            raise invalid_recovery()
    else:
        proof = reset_proof(request)
        if not proof:
            raise invalid_recovery()
        user, grant = await use_email_token(db, proof, RESET_PURPOSES)
        if not eligible_for_reset(user, grant.purpose):
            raise invalid_recovery()
    user.password_hash = await hash_password(password)
    await invalidate_action_tokens(db, user)
    await revoke(db, user)
    await db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.session_id.in_(
                select(DeviceSession.id).where(DeviceSession.user_id == user.id)
            ),
            RefreshToken.used_at.is_(None),
        )
        .values(used_at=now())
    )
    await account_notice(db, user, "password_changed")
    demo = disposable_demo_user(user)
    if user.notify_security and (demo or verified_mailbox(user)):
        enqueue_mail(
            db,
            user.email,
            "password_changed",
            "FlowEngine password reset",
            "Your FlowEngine password was reset and your previous sessions were signed out.",
            simulated=demo,
        )
    await db.commit()
    return user


async def revoke_recovery_devices(db, user: User) -> None:
    await db.execute(
        update(ActionToken)
        .where(
            ActionToken.user_id == user.id,
            ActionToken.used_at.is_(None),
            ActionToken.purpose.in_(RESET_PURPOSES | RECOVERY_KEYS | {EMAIL_LINK, DEMO_TRUST}),
        )
        .values(used_at=now())
    )


def invalid_recovery():
    return HTTPException(400, "Recovery could not be verified. Check your details and try again.")
