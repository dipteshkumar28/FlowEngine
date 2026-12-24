import hmac

import httpx
import jwt
from fastapi import HTTPException

from app.core.config import settings


async def verify_captcha(token: str):
    status = settings.captcha_status
    if status == "test-disabled":
        return
    if status != "ready":
        raise HTTPException(503, "reCAPTCHA is unavailable. Contact the administrator.")
    if not token:
        raise HTTPException(400, "Complete the reCAPTCHA checkbox")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.post(
                "https://www.google.com/recaptcha/api/siteverify",
                data={
                    "secret": settings.recaptcha_secret_key.get_secret_value(),
                    "response": token,
                },
            )
            response.raise_for_status()
            result = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "reCAPTCHA is temporarily unavailable") from exc
    if not isinstance(result, dict):
        raise HTTPException(503, "reCAPTCHA is temporarily unavailable")
    errors = result.get("error-codes")
    if isinstance(errors, list) and any(
        code in ("missing-input-secret", "invalid-input-secret") for code in errors
    ):
        raise HTTPException(503, "reCAPTCHA is unavailable. Contact the administrator.")
    if result.get("success") is not True or (
        result.get("hostname") != settings.recaptcha_hostname
        and not (
            settings.app_env == "test"
            and settings.recaptcha_site_key.startswith("6LeIxAcT")
            and result.get("hostname") == "testkey.google.com"
        )
    ):
        raise HTTPException(400, "Complete a new reCAPTCHA challenge")


async def google_identity(code: str, verifier: str, nonce: str):
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "code_verifier": verifier,
                    "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret.get_secret_value(),
                    "redirect_uri": settings.google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            response.raise_for_status()
            raw = response.json()["id_token"]
            jwks = await client.get("https://www.googleapis.com/oauth2/v3/certs")
            jwks.raise_for_status()
        return verified_google_claims(raw, jwks.json(), settings.google_client_id, nonce)
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, StopIteration, TypeError, ValueError) as exc:
        raise HTTPException(400, "Google sign-in could not be verified") from exc


def verified_google_claims(raw, jwks, audience, nonce):
    kid = jwt.get_unverified_header(raw)["kid"]
    key = next(key for key in jwks["keys"] if key["kid"] == kid)
    claims = jwt.decode(
        raw,
        jwt.PyJWK.from_dict(key, algorithm="RS256").key,
        algorithms=["RS256"],
        audience=audience,
        issuer=["https://accounts.google.com", "accounts.google.com"],
        options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
    )
    if claims.get("azp", audience) != audience:
        raise ValueError("Wrong authorized party")
    if not hmac.compare_digest(claims["nonce"], nonce) or claims.get("email_verified") is not True:
        raise ValueError("Invalid Google identity")
    return claims
