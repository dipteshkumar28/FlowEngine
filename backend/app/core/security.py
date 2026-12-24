import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import UUID

import bcrypt
import jwt
from fastapi import HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.models.account import now

ACCESS_AGE = 600
SESSION_AGE = 30 * 86400
KEY = settings.jwt_secret.get_secret_value()
PREFIX = "__Host-" if settings.cookie_secure else ""
ACCESS = PREFIX + "flow_access"
REFRESH = PREFIX + "flow_refresh"
BROWSER = PREFIX + "flow_browser"
OAUTH = PREFIX + "flow_oauth"


def random_token():
    return secrets.token_urlsafe(32)


def digest(value: str):
    return hashlib.sha256(value.encode()).hexdigest()


def set_cookie(response: Response, key: str, value: str, age: int):
    response.set_cookie(
        key, value, max_age=age, httponly=True, secure=settings.cookie_secure, samesite="lax"
    )


def clear_cookie(response: Response, key: str):
    response.delete_cookie(key, httponly=True, secure=settings.cookie_secure, samesite="lax")


def encode_claims(kind: str, lifetime: int, **claims):
    return jwt.encode(
        {"kind": kind, "exp": now() + timedelta(seconds=lifetime), **claims},
        KEY,
        algorithm="HS256",
    )


def decode_claims(value: str, kind: str):
    try:
        claims = jwt.decode(value, KEY, algorithms=["HS256"], options={"require": ["exp", "kind"]})
        return claims if claims["kind"] == kind else {}
    except jwt.InvalidTokenError:
        return {}


def session_id(request: Request):
    return decode_claims(request.cookies.get(ACCESS, ""), "access").get("sid", "")


def refresh_parts(request: Request):
    raw = request.cookies.get(REFRESH, "")
    sid, _, secret = raw.partition(".")
    try:
        if len(secret) == 43:
            return UUID(sid), digest(raw)
    except ValueError:
        pass
    raise HTTPException(401, "Sign in to continue")


def csrf_token(browser: str, session: str):
    return hmac.new(KEY.encode(), f"csrf:{browser}:{session}".encode(), "sha256").hexdigest()


def csrf_session(request: Request):
    # Bind to the stable device ID even when the access cookie has expired.
    try:
        return str(refresh_parts(request)[0])
    except HTTPException:
        return session_id(request)


async def require_csrf(request: Request):
    browser = request.cookies.get(BROWSER, "")
    supplied = request.headers.get("X-CSRF-Token", "")
    if (
        request.headers.get("origin") != settings.frontend_origin
        or not browser
        or len(supplied) != 64
        or not supplied.isascii()
        or not hmac.compare_digest(supplied, csrf_token(browser, csrf_session(request)))
    ):
        raise HTTPException(403, "Invalid request origin or CSRF token")
 

async def hash_password(password: str):
    return (await run_in_threadpool(bcrypt.hashpw, password.encode(), bcrypt.gensalt(12))).decode()


DUMMY_HASH = bcrypt.hashpw(b"invalid-password", bcrypt.gensalt(12))


async def check_password(password: str, expected: str | None):
    candidate = password.encode()
    if len(candidate) > 72:
        return False
    matched = await run_in_threadpool(
        bcrypt.checkpw, candidate, expected.encode() if expected else DUMMY_HASH
    )
    return bool(expected and matched)
