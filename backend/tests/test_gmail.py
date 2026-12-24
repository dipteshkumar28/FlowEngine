import base64
import os
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from test_accounts import API, browser, create_account, write
from test_workspaces import workspace

from app.api import gmail as gmail_api
from app.db.session import Session
from app.email import gmail_delivery
from app.engine.values import RetryableWorkflowError
from app.integrations.gmail import SEND_SCOPE
from app.models.gmail import GmailAccount

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_scoped_consent_identity_encrypted_refresh_and_mock_delivery(monkeypatch):
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    monkeypatch.setenv("FLOWENGINE_VAULT_ACTIVE_KEY", "local")
    monkeypatch.setenv("FLOWENGINE_VAULT_KEYS", '{"local":"' + key + '"}')
    monkeypatch.setenv("FLOWENGINE_GMAIL_CLIENT_ID", "mock-client")
    monkeypatch.setenv("FLOWENGINE_GMAIL_CLIENT_SECRET", "mock-secret")
    refresh = "mock-refresh-" + uuid4().hex
    claim = {"email": "unregistered@example.com", "sub": "google-sub"}
    revoked = []

    async def authorize(config, code, verifier, nonce):
        assert config.client_id == "mock-client" and code == "one-time-code" and verifier and nonce
        return claim, refresh

    async def revoke(value):
        revoked.append(value)
        return True

    monkeypatch.setattr(gmail_api, "exchange_identity", authorize)
    monkeypatch.setattr(gmail_api, "revoke_refresh", revoke)
    async with browser() as client:
        email = await create_account(client)
        actor = UUID((await client.get(API + "/auth/me")).json()["id"])

        async def begin():
            response = await write(client, "POST", "/gmail/authorize", json={})
            assert response.status_code == 200, response.text
            params = parse_qs(urlsplit(response.json()["url"]).query)
            assert params["scope"][0].split() == ["openid", "email", SEND_SCOPE]
            assert params["access_type"] == ["offline"]
            assert params["code_challenge_method"] == ["S256"]
            assert "mock-secret" not in response.text
            return params["state"][0]

        async def callback(state):
            return await client.get(
                API + "/gmail/callback", params={"state": state, "code": "one-time-code"}
            )

        state = await begin()
        assert (await callback(state)).headers["location"].endswith("gmail=failed")
        claim["email"] = email
        assert (await callback(state)).headers["location"].endswith("gmail=failed")
        assert (await callback(await begin())).headers["location"].endswith("gmail=connected")
        assert (await client.get(API + "/gmail")).json()["email"] == email
        async with Session() as db:
            saved = await db.get(GmailAccount, actor)
            assert refresh.encode() not in saved.encrypted_refresh

        sent = []

        def provider(request):
            if request.url.host == "oauth2.googleapis.com":
                assert refresh.encode() in request.content
                return httpx.Response(
                    200, json={"access_token": "access-only-on-backend", "scope": SEND_SCOPE}
                )
            assert request.url.host == "gmail.googleapis.com"
            assert request.headers["authorization"] == "Bearer access-only-on-backend"
            import json

            mime = base64.urlsafe_b64decode(json.loads(request.content)["raw"])
            assert ("From: " + email).encode() in mime
            assert b"To: eligible@example.com" in mime
            sent.append(True)
            return httpx.Response(429 if len(sent) == 1 else 200, json={"id": "mock-message"})

        original = httpx.AsyncClient
        monkeypatch.setattr(
            gmail_delivery,
            "httpx",
            SimpleNamespace(
                AsyncClient=lambda **kwargs: original(
                    transport=httpx.MockTransport(provider), **kwargs
                ),
                HTTPError=httpx.HTTPError,
            ),
        )
        delivery_id = uuid4()
        with pytest.raises(RetryableWorkflowError):
            await gmail_delivery.deliver_gmail(
                delivery_id, actor, None, "eligible@example.com", "Report", "Sample", "REPORT"
            )
        # Set the retry timestamp on this isolated attempt instead of sleeping.
        async with Session.begin() as db:
            from datetime import timedelta

            from app.models.account import now
            from app.models.gmail import GmailDelivery

            delivery = await db.get(GmailDelivery, delivery_id)
            delivery.updated_at = now() - timedelta(seconds=2)
        for _ in range(2):
            result = await gmail_delivery.deliver_gmail(
                delivery_id, actor, None, "eligible@example.com", "Report", "Sample", "REPORT"
            )
            assert result["state"] == "SENT"
        assert len(sent) == 2
        history = (await client.get(API + "/gmail/deliveries")).json()
        assert history[0]["attempts"] == 2 and history[0]["provider_id"] == "mock-message"
        assert refresh not in str(history)
        assert (await write(client, "DELETE", "/gmail", json={})).json()["connected"] is False
        assert revoked == [refresh]


async def test_gmail_invitation_delivery_status_tracks_provider_outcome(monkeypatch):
    from app.api import invitations
    from app.engine.values import WorkflowError

    outcomes = ["FAILED", "SENT"]
    attempts = []

    async def deliver(delivery_id, actor_id, execution_id, recipient, subject, body, purpose):
        attempts.append((delivery_id, recipient, purpose))
        assert execution_id is None and recipient.endswith("@example.com")
        assert "workspace invitation" in subject and "#token=" in body
        if outcomes.pop(0) == "FAILED":
            raise WorkflowError("Provider declined delivery")
        return {"state": "SENT"}

    monkeypatch.setattr(invitations, "deliver_gmail", deliver)
    async with browser() as client:
        await create_account(client)
        root = await workspace(client, "Invitation delivery")
        recipient = f"gmail-mock-{uuid4().hex}@example.com"
        reply = await write(
            client,
            "POST",
            root + "/invitations",
            json={
                "email": recipient,
                "scope": "WORKSPACE",
                "role": "VIEWER",
                "delivery": "GMAIL",
            },
        )
        assert reply.status_code == 201, reply.text
        assert reply.json()["email_delivery"] == "FAILED"
        followup = await write(
            client,
            "POST",
            root + "/invitations/" + reply.json()["id"] + "/resend?delivery=GMAIL",
            json={},
        )
        assert followup.status_code == 200, followup.text
        assert followup.json()["email_delivery"] == "SENT"
        assert len(attempts) == 2 and attempts[0][0] != attempts[1][0]


async def test_pending_gmail_invitation_recovers_durable_provider_receipt():
    from datetime import timedelta
    from uuid import uuid5

    from app.models.account import now
    from app.models.gmail import GmailDelivery
    from app.models.workspace import Invitation

    async with browser() as client:
        await create_account(client)
        actor = UUID((await client.get(API + "/auth/me")).json()["id"])
        root = await workspace(client, "Gmail reconciliation")
        workspace_id = UUID(root.split("/")[-1])
        invitation_id = uuid4()
        moment = now()
        token_digest = uuid4().hex
        recipient = f"reconcile-{uuid4().hex}@example.com"
        delivery_id = uuid5(invitation_id, token_digest)
        async with Session.begin() as db:
            db.add(
                Invitation(
                    id=invitation_id,
                    workspace_id=workspace_id,
                    inviter_id=actor,
                    email=recipient,
                    scope="WORKSPACE",
                    role="VIEWER",
                    status="PENDING",
                    token_digest=token_digest,
                    expires_at=moment + timedelta(days=1),
                    updated_at=moment,
                )
            )
            db.add(
                GmailDelivery(
                    id=delivery_id,
                    user_id=actor,
                    recipient=recipient,
                    purpose="INVITATION",
                    state="SENT",
                    attempts=1,
                    provider_id="mock-receipt",
                    created_at=moment + timedelta(seconds=1),
                    updated_at=moment + timedelta(seconds=2),
                )
            )
        await gmail_delivery.reconcile_deliveries()
        listed = await client.get(API + root + "/invitations")
        assert listed.status_code == 200, listed.text
        assert (
            next(item for item in listed.json() if item["id"] == str(invitation_id))["email_delivery"]
            == "SENT"
        )
