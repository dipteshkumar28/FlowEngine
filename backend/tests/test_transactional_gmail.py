from datetime import timedelta
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select
from test_accounts import API, NEW_PASSWORD, PASSWORD, browser, create_account, write
from test_google import callback, verify_google_signup

from app.api import google as google_routes
from app.core.config import settings
from app.core.security import digest
from app.db.session import Session
from app.email import delivery, transactional
from app.engine.values import RetryableWorkflowError
from app.models.account import ActionToken, User, now
from app.models.mail import TransactionalMail
from app.services.recovery import EMAIL_VERIFY, queue_account_link

pytestmark = pytest.mark.asyncio(loop_scope="session")


def message_token(message):
    return parse_qs(urlsplit(message[2].split()[-1]).fragment)["token"][0]


async def password_signup(client, email):
    credentials = {"email": email, "password": PASSWORD}
    response = await write(
        client,
        "POST",
        "/auth/signup",
        json={
            **credentials,
            "name": "Mail recipient",
            "confirmation": PASSWORD,
        },
    )
    assert response.status_code == 201
    assert response.json()["message"].startswith("Account created.")
    return credentials


async def legacy_pending_signup(client, email):
    credentials = await password_signup(client, email)
    async with Session.begin() as db:
        user = await db.scalar(select(User).where(User.email == email))
        user.email_verification_pending = True
        queue_account_link(db, user, EMAIL_VERIFY)
    return credentials


async def test_password_signup_does_not_send_verification_for_a_gmail_address(dedicated_sender):
    async with browser() as client:
        email = f"unconfirmed-{uuid4().hex}@gmail.com"
        credentials = await password_signup(client, email)
        login = await write(client, "POST", "/auth/login", json=credentials)
        assert login.status_code == 200 and not login.json()["verified"]
        assert not login.json()["google_linked"] and login.json()["can_collaborate"]
        await transactional.deliver_transactional_pending()
        assert all(message[0] != email for message in dedicated_sender)


async def signup_recipient(client, captured):
    email = f"mail-{uuid4().hex}@example.com"
    credentials = await legacy_pending_signup(client, email)
    assert (await write(client, "POST", "/auth/login", json=credentials)).status_code == 403
    await transactional.deliver_transactional_pending()
    verification = [item for item in captured if item[0] == email][-1]
    token = message_token(verification)
    payload = {"password": PASSWORD, "token": token}
    assert (await write(client, "POST", "/auth/verify-email", json={"token": token})).status_code == 400
    assert (
        await write(
            client, "POST", "/auth/verify-email", json={**payload, "password": NEW_PASSWORD}
        )
    ).status_code == 400
    assert (await write(client, "POST", "/auth/verify-email", json=payload)).status_code == 200
    assert (await write(client, "POST", "/auth/verify-email", json=payload)).status_code == 400
    result = await write(client, "POST", "/auth/login", json=credentials)
    assert result.status_code == 200 and result.json()["verified"] is True
    return email, result.json()["id"]


@pytest.mark.parametrize("linked", [False, True])
async def test_verified_registration_and_email_recovery(dedicated_sender, linked, monkeypatch):
    from app.api import auth

    async def verify_captcha(_token):
        return None

    async with browser() as original, browser(loopback=linked) as recovery:
        email, identifier = await signup_recipient(original, dedicated_sender)
        if linked:
            from uuid import UUID

            async with Session.begin() as db:
                user = await db.get(User, UUID(identifier))
                user.google_sub = str(uuid4())
                user.google_verified_email = email
                user.password_hash = None
        monkeypatch.setattr(settings, "app_env", "development")
        monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
        requested = await write(recovery, "POST", "/auth/forgot-password", json={"email": email})
        assert requested.status_code == 200
        expected_message = (
            "Verified Google account. Reset email queued. Check your inbox."
            if linked
            else "If the address is eligible, check your email for a password reset link."
        )
        assert requested.json() == {"message": expected_message}
        if not linked:
            async with browser(loopback=True) as local:
                check = await write(local, "POST", "/auth/forgot-password", json={"email": email})
                assert check.json() == {"recovery_key_required": True}
        reset = {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD}
        assert (
            await write(recovery, "POST", "/auth/reset-password", json=reset)
        ).status_code == 400
        await transactional.deliver_transactional_pending()
        links = [
            message for message in dedicated_sender if message[0] == email and "Reset" in message[1]
        ]
        assert len(links) == 1
        token = message_token(links[-1])
        async with Session.begin() as db:
            stored = await db.get(ActionToken, digest(token))
            stored.expires_at = now() - timedelta(seconds=1)
        assert (
            await write(recovery, "POST", "/auth/reset-password/verify", json={"token": token})
        ).status_code == 400
        await write(recovery, "POST", "/auth/forgot-password", json={"email": email})
        await transactional.deliver_transactional_pending()
        token = message_token(
            [item for item in dedicated_sender if item[0] == email and "Reset" in item[1]][-1]
        )
        assert (
            await write(recovery, "POST", "/auth/reset-password/verify", json={"token": token})
        ).status_code == 200
        assert (
            await write(original, "POST", "/auth/reset-password/verify", json={"token": token})
        ).status_code == 400
        assert (
            await write(recovery, "POST", "/auth/reset-password", json=reset)
        ).status_code == 200
        assert (await original.get(API + "/auth/me")).status_code == 401
        assert (await write(original, "POST", "/auth/refresh")).status_code == 401
        login = await write(
            recovery, "POST", "/auth/login", json={"email": email, "password": NEW_PASSWORD}
        )
        assert login.json()["id"] == identifier


async def test_demo_and_real_invitation_delivery(dedicated_sender, monkeypatch):
    demo = f"demo-{uuid4().hex}@sandbox.test"
    peer_email = f"demo-peer-{uuid4().hex}@sandbox.test"
    monkeypatch.setattr(settings, "disposable_demo_emails", f"{demo},{peer_email}")
    async with browser() as fake, browser() as real, browser() as sender, browser() as peer:
        credentials = {"email": demo, "password": PASSWORD}
        signup = await write(
            fake,
            "POST",
            "/auth/signup",
            json={**credentials, "name": "Demo", "confirmation": PASSWORD},
        )
        assert signup.status_code == 201
        login = await write(fake, "POST", "/auth/login", json=credentials)
        assert login.status_code == 200 and login.json()["is_demo"] and not login.json()["verified"]
        email, _ = await signup_recipient(real, dedicated_sender)
        sender_email = f"google-owner-{uuid4().hex}@gmail.com"
        monkeypatch.setattr(settings, "google_client_id", "workspace-test-client")
        monkeypatch.setattr(settings, "google_client_secret", SecretStr("workspace-test-secret"))
        monkeypatch.setattr(google_routes, "google_identity", AsyncMock(return_value={
            "sub": uuid4().hex, "email": sender_email, "email_verified": True,
        }))
        await callback(sender, intent="signup", email=sender_email, destination="/login?google=check_email")
        await verify_google_signup(sender, dedicated_sender, sender_email)
        target = {"role": "VIEWER", "scope": "WORKSPACE", "target_ids": []}
        company = await write(fake, "POST", "/workspaces", json={"name": "Demo", "kind": "COMPANY"})
        assert company.status_code == 201 and company.json()["role"] == "OWNER"
        path = f"/workspaces/{company.json()['id']}"
        for channel in ("SYSTEM", "GMAIL"):
            blocked = await write(
                fake, "POST", path + "/invitations",
                json={**target, "email": email, "delivery": channel},
            )
            assert blocked.status_code == 403
        assert (await fake.get(API + path + "/credentials")).status_code == 403

        peer_credentials = await password_signup(peer, peer_email)
        assert (await write(peer, "POST", "/auth/login", json=peer_credentials)).status_code == 200
        link = await write(fake, "POST", path + "/invitations", json={**target, "email": peer_email, "delivery": "IN_APP"})
        assert link.status_code == 201 and link.json()["email_delivery"] == "NOT_REQUESTED"
        accepted = await write(
            peer, "POST", "/invitations/decision",
            json={"invitation_id": link.json()["id"], "decision": "ACCEPT"},
        )
        assert accepted.status_code == 200 and accepted.json()["status"] == "ACCEPTED"
        assert (await peer.get(API + path)).json()["role"] == "VIEWER"
        assert (await peer.get(API + path + "/members")).status_code == 404

        company = await write(
            sender, "POST", "/workspaces", json={"name": "Verified company", "kind": "COMPANY"}
        )
        invite = await write(
            sender, "POST", f"/workspaces/{company.json()['id']}/invitations",
            json={**target, "email": email},
        )
        assert invite.json()["email_delivery"] == "SENT"
        message = [row for row in dedicated_sender if row[0] == email and "invitation" in row[1]][
            -1
        ]
        acceptance = await write(
            real,
            "POST",
            "/invitations/decision",
            json={"token": message_token(message), "decision": "ACCEPT"},
        )
        assert acceptance.status_code == 200 and acceptance.json()["status"] == "ACCEPTED"
        workspace = await write(
            real, "POST", "/workspaces", json={"name": "Verified company", "kind": "COMPANY"}
        )
        invite = await write(
            real,
            "POST",
            f"/workspaces/{workspace.json()['id']}/invitations",
            json={**target, "email": demo, "delivery": "IN_APP"},
        )
        assert invite.json()["email_delivery"] == "NOT_REQUESTED"
        assert (
            await write(
                fake,
                "POST",
                "/invitations/decision",
                json={"invitation_id": invite.json()["id"], "decision": "ACCEPT"},
            )
        ).status_code == 200
        await transactional.deliver_transactional_pending()
        assert all(row[0] != demo for row in dedicated_sender)


async def test_unregistered_email_invitee_verifies_and_redeems_once(dedicated_sender):
    email = f"invited-{uuid4().hex}@gmail.com"
    async with browser() as owner, browser() as recipient:
        inviter_email = await create_account(owner)
        company = await write(owner, "POST", "/workspaces", json={"name": "Email collaboration", "kind": "COMPANY"})
        path = "/workspaces/" + company.json()["id"]
        invite = await write(owner, "POST", path + "/invitations", json={
            "email": email, "scope": "WORKSPACE", "role": "EDITOR", "delivery": "SYSTEM",
        })
        assert invite.status_code == 201 and invite.json()["email_delivery"] == "SENT"
        assert [message[0] for message in dedicated_sender] == [email]
        original_token = message_token(dedicated_sender[-1])
        resent = await write(owner, "POST", path + "/invitations/" + invite.json()["id"] + "/resend")
        assert resent.status_code == 200 and resent.json()["email_delivery"] == "SENT"
        assert [message[0] for message in dedicated_sender] == [email, email]
        assert original_token != message_token(dedicated_sender[-1])
        async with Session() as db:
            assert await db.scalar(select(TransactionalMail.id).where(
                TransactionalMail.invitation_id == UUID(invite.json()["id"]),
            )) is None
        body = dedicated_sender[-1][2]
        assert all(value in body for value in (inviter_email, "Email collaboration", "Editor", "UTC", "accept=1"))
        invitation_proof = {"token": message_token(dedicated_sender[-1])}
        assert (await write(owner, "POST", "/invitations/preview", json=invitation_proof)).status_code == 404
        credentials = {"email": email, "password": PASSWORD}
        signup = await write(recipient, "POST", "/auth/signup", json={
            **credentials, "name": "Invitee", "confirmation": PASSWORD,
            "invitation_token": invitation_proof["token"],
        })
        assert signup.status_code == 201 and "verify" in signup.json()["message"]
        assert (await write(recipient, "POST", "/auth/login", json=credentials)).status_code == 403
        await transactional.deliver_transactional_pending()
        verify = await write(recipient, "POST", "/auth/verify-email", json={
            "token": message_token(dedicated_sender[-1]), "password": PASSWORD,
        })
        assert verify.status_code == 200
        assert (await write(recipient, "POST", "/auth/login", json=credentials)).status_code == 200
        assert (await write(recipient, "POST", "/invitations/preview", json={"token": original_token})).status_code == 404
        decision = {**invitation_proof, "decision": "ACCEPT"}
        assert (await write(recipient, "POST", "/invitations/decision", json=decision)).status_code == 200
        assert (await write(recipient, "POST", "/invitations/decision", json=decision)).status_code == 404
        assert (await recipient.get(API + path)).json()["role"] == "EDITOR"


async def test_expired_signup_verification_stays_expired(dedicated_sender):
    async with browser() as client:
        email = f"expiry-{uuid4().hex}@example.com"
        await legacy_pending_signup(client, email)
        await transactional.deliver_transactional_pending()
        token = message_token([item for item in dedicated_sender if item[0] == email][-1])
        async with Session.begin() as db:
            record = await db.get(ActionToken, digest(token))
            record.expires_at = now() - timedelta(seconds=1)
        assert (
            await write(
                client, "POST", "/auth/verify-email", json={"token": token, "password": PASSWORD}
            )
        ).status_code == 400
        assert (
            await write(client, "POST", "/auth/resend-verification", json={"email": email})
        ).status_code == 404
        await transactional.deliver_transactional_pending()
        assert len([item for item in dedicated_sender if item[0] == email]) == 1


async def test_gmail_refresh_send_and_retry_classification(dedicated_sender, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(settings, "gmail_client_id", "client")
    monkeypatch.setattr(settings, "gmail_client_secret", SecretStr("secret"))
    monkeypatch.setattr(settings, "gmail_refresh_token", SecretStr("refresh"))
    monkeypatch.setattr(settings, "gmail_sender_email", "sender@example.com")
    requests = []
    send_status = 200

    def provider(request):
        requests.append(request)
        if request.url.host == "oauth2.googleapis.com":
            assert parse_qs(request.content.decode())["grant_type"] == ["refresh_token"]
            return httpx.Response(200, json={"access_token": "test-access"})
        assert request.headers["Authorization"] == "Bearer test-access"
        return httpx.Response(send_status, json={"id": "test-delivery-id"})

    client = httpx.AsyncClient
    monkeypatch.setattr(
        delivery.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(provider), **kwargs),
    )
    sender = delivery.GmailSender()
    identifier = uuid4()
    assert (
        await sender.deliver("recipient@example.com", "Test", "Message", identifier)
        == "test-delivery-id"
    )
    send_status = 429
    with pytest.raises(RetryableWorkflowError):
        await sender.deliver("recipient@example.com", "Test", "Message", identifier)
    send_status = 502
    with pytest.raises(delivery.DeliveryUncertain):
        await sender.deliver("recipient@example.com", "Test", "Message", identifier)
    assert len(requests) == 6


async def test_transactional_mail_tracks_retries(dedicated_sender, monkeypatch):
    async with Session.begin() as db:
        transactional.enqueue_mail(db, "recipient@example.com", "retry_test", "Test", "Message")
    original_delivery = transactional.GmailSender.deliver

    async def retry_once(*_args):
        raise RetryableWorkflowError("Retry later")

    monkeypatch.setattr(transactional.GmailSender, "deliver", retry_once)
    await transactional.deliver_transactional_pending()
    async with Session.begin() as db:
        row = await db.scalar(
            select(TransactionalMail).where(TransactionalMail.kind == "retry_test")
        )
        assert row.state == "PENDING" and row.attempts == 1 and row.encrypted_message
        row.due_at = now() - timedelta(seconds=1)
    monkeypatch.setattr(transactional.GmailSender, "deliver", original_delivery)
    await transactional.deliver_transactional_pending()
    async with Session() as db:
        row = await db.scalar(
            select(TransactionalMail).where(TransactionalMail.kind == "retry_test")
        )
        assert (
            row.state == "SENT"
            and row.attempts == 2
            and row.provider_id
            and row.encrypted_message is None
        )
