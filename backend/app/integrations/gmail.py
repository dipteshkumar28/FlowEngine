import base64
from email.message import EmailMessage
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import settings
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.integrations.google import verified_google_claims
from app.services.vault import decrypt_secret, encrypt_secret

SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
JWKS = "https://www.googleapis.com/oauth2/v3/certs"
SEND = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


class GmailSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="FLOWENGINE_GMAIL_", extra="ignore"
    )

    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    redirect_uri: str = "http://localhost:8100/api/v1/gmail/callback"

    @property
    def enabled(self):
        return bool(self.client_id and self.client_secret.get_secret_value())

    @model_validator(mode="after")
    def validate_configuration(self):
        redirect = urlsplit(self.redirect_uri)
        if redirect.scheme not in {"http", "https"} or not redirect.hostname:
            raise ValueError("Configure a valid Gmail redirect URL")
        if self.enabled and settings.app_env == "production" and redirect.scheme != "https":
            raise ValueError("Production Gmail consent requires HTTPS")
        return self


def refresh_aad(account):
    return f"gmail:{account.user_id}:{account.google_sub}:{account.email}".encode()


def save_refresh(account, refresh):
    account.encrypted_refresh = encrypt_secret({"refresh": refresh}, refresh_aad(account))


def refresh_value(account):
    return decrypt_secret(account.encrypted_refresh, refresh_aad(account))["refresh"]


async def exchange_identity(config, code, verifier, nonce):
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            TOKEN,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "client_id": config.client_id,
                "client_secret": config.client_secret.get_secret_value(),
                "redirect_uri": config.redirect_uri,
            },
        )
        response.raise_for_status()
        token = response.json()
        if SEND_SCOPE not in token["scope"].split() or not token.get("refresh_token"):
            raise WorkflowError("Gmail sending permission and offline access are required")
        keys = await client.get(JWKS)
        keys.raise_for_status()
        claims = verified_google_claims(token["id_token"], keys.json(), config.client_id, nonce)
        return claims, token["refresh_token"]


class RevokedGmail(WorkflowError):
    pass


async def refresh_access(client, config, refresh):
    try:
        response = await client.post(
            TOKEN,
            data={
                "grant_type": "refresh_token",
                "client_id": config.client_id,
                "client_secret": config.client_secret.get_secret_value(),
                "refresh_token": refresh,
            },
        )
        if response.status_code == 400 and response.json().get("error") == "invalid_grant":
            raise RevokedGmail("Gmail authorization has been revoked")
        if response.status_code == 429 or response.status_code >= 500:
            raise RetryableWorkflowError("Gmail authorization is temporarily unavailable")
        response.raise_for_status()
        body = response.json()
        if "scope" in body and SEND_SCOPE not in body["scope"].split():
            raise RevokedGmail("Gmail sending permission has been revoked")
        return body["access_token"], body.get("refresh_token")
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        raise RetryableWorkflowError("Gmail authorization is temporarily unavailable") from exc
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        if isinstance(exc, WorkflowError):
            raise
        raise WorkflowError("Gmail authorization failed") from exc


def message_payload(sender, recipient, subject, body, delivery_id):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message["Message-ID"] = f"<{delivery_id}@flowengine.local>"
    message.set_content(body)
    return {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}


async def revoke_refresh(refresh):
    async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
        return (await client.post(REVOKE, data={"token": refresh})).is_success
