"""Transactional Gmail transport, separate from per-user workflow Gmail."""

import base64
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
from types import SimpleNamespace
from typing import Protocol
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
from fastapi import HTTPException

from app.core.config import settings
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.integrations.gmail import SEND, refresh_access


class DeliveryUncertain(WorkflowError):
    pass


def message_payload(recipient: str, subject: str, body: str, identifier) -> dict:
    message = EmailMessage()
    message["From"] = Address(
        display_name=settings.gmail_sender_name, addr_spec=settings.gmail_sender_email
    )
    message["To"] = Address(addr_spec=recipient)
    message["Subject"] = subject
    message["Message-ID"] = f"<{identifier}@flowengine.local>"
    message.set_content(body)
    blocks = []
    for paragraph in body.split("\n\n"):
        if paragraph.startswith(("https://", "http://localhost:", "http://127.0.0.1:")) and not any(
            character.isspace() for character in paragraph
        ):
            link = urlsplit(paragraph)
            invitation = link.path == "/invitation" and parse_qs(link.fragment).get("accept") == ["1"]
            label = "Accept Invitation" if invitation else "Continue in FlowEngine"
            blocks.append(
                f'<p><a href="{escape(paragraph, quote=True)}" '
                'style="display:inline-block;background:#ad392a;color:white;padding:12px 18px;'
                f'border-radius:6px;text-decoration:none;font-weight:bold">{label}</a></p>'
            )
        else:
            blocks.append(f"<p>{escape(paragraph).replace(chr(10), '<br>')}</p>")
    message.add_alternative(
        '<!doctype html><html><head><meta name="viewport" content="width=device-width"></head>'
        '<body style="margin:0;padding:20px;font-family:Arial,sans-serif;color:#25252b">'
        '<main style="max-width:560px;margin:auto;line-height:1.55">'
        "<strong>FlowEngine</strong>" + "".join(blocks) + "</main></body></html>",
        subtype="html",
    )
    return {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}


class GmailSender:
    async def deliver(self, recipient: str, subject: str, body: str, identifier) -> str:
        config = SimpleNamespace(
            client_id=settings.gmail_client_id, client_secret=settings.gmail_client_secret
        )
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            access, _ = await refresh_access(
                client, config, settings.gmail_refresh_token.get_secret_value()
            )
            try:
                response = await client.post(
                    SEND,
                    json=message_payload(recipient, subject, body, identifier),
                    headers={"Authorization": f"Bearer {access}"},
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                raise RetryableWorkflowError("Gmail connection unavailable") from exc
            except httpx.RequestError as exc:
                raise DeliveryUncertain("Gmail send outcome unknown") from exc
            if response.status_code == 429:
                raise RetryableWorkflowError("Gmail send rate limited")
            if response.status_code == 403:
                try:
                    reasons = {
                        item.get("reason")
                        for item in response.json().get("error", {}).get("errors", [])
                    }
                except (AttributeError, TypeError, ValueError):
                    reasons = set()
                if reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
                    raise RetryableWorkflowError("Gmail send rate limited")
            if response.status_code >= 500:
                raise DeliveryUncertain("Gmail send outcome unknown")
            if not response.is_success:
                raise WorkflowError("Gmail rejected the message")
            try:
                provider_id = response.json()["id"]
                if not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 128:
                    raise ValueError
                return provider_id
            except (KeyError, ValueError, TypeError) as exc:
                raise DeliveryUncertain("Gmail returned no delivery identifier") from exc

    async def send(self, recipient: str, subject: str, body: str) -> None:
        try:
            await self.deliver(recipient, subject, body, uuid4())
        except WorkflowError as exc:
            raise HTTPException(503, "System email delivery is currently unavailable") from exc


class EmailSender(Protocol):
    async def send(self, recipient: str, subject: str, body: str) -> None: ...


def email_sender() -> EmailSender | None:
    return GmailSender() if settings.transactional_gmail_enabled else None


def email_delivery_state() -> str:
    return "available" if email_sender() is not None else "disabled"


async def send_email(recipient: str, subject: str, body: str):
    sender = email_sender()
    if sender is None:
        raise HTTPException(503, "System email delivery is currently unavailable")
    await sender.send(recipient, subject, body)
