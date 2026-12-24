from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from pydantic import SecretStr
from test_accounts import API, NEW_PASSWORD, PASSWORD, browser, create_account, write

from app.api import google as routes
from app.core.config import settings
from app.core.security import BROWSER
from app.db.session import Session
from app.email.transactional import deliver_transactional_pending
from app.integrations import google
from app.models.account import User, now

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_signup_captcha_and_csrf(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "recaptcha_site_key", "mock-checkbox")
    monkeypatch.setattr(settings, "recaptcha_secret_key", SecretStr("mock-secret"))
    verification = httpx.Request("POST", "https://www.google.com/recaptcha/api/siteverify")
    provider = AsyncMock(
        side_effect=[
            httpx.Response(
                200,
                request=verification,
                json={"success": False, "error-codes": ["invalid-input-response"]},
            ),
            httpx.Response(
                200,
                request=verification,
                json={"success": False, "error-codes": ["timeout-or-duplicate"]},
            ),
            httpx.Response(
                200, request=verification, json={"success": True, "hostname": "localhost"}
            ),
        ]
    )
    monkeypatch.setattr(httpx.AsyncClient, "post", provider)
    email = f"captcha-{uuid4().hex}@example.com"
    payload = {
        "name": "Ada",
        "email": email,
        "password": "twelve characters",
        "captcha": "checkbox-proof",
    }
    path = API + "/auth/signup"
    async with browser() as client:
        config = await client.get(API + "/auth/csrf")
        state = config.json()
        assert not state["google_enabled"] and not state["has_session"]
        assert "httponly" in config.headers["set-cookie"].lower()
        assert "mock-secret" not in config.text
        token = {"X-CSRF-Token": state["token"]}
        assert (await client.request("POST", path, json=payload)).status_code == 403
        assert (
            await client.request(
                "POST",
                path,
                json=payload,
                headers={
                    "X-CSRF-Token": "0" * 64,
                },
            )
        ).status_code == 403
        assert (
            await client.request(
                "POST",
                path,
                json=payload,
                headers={
                    **token,
                    "Origin": "http://localhost:8100",
                },
            )
        ).status_code == 403
        client.cookies.delete(BROWSER)
        assert (await client.request("POST", path, json=payload, headers=token)).status_code == 403
        assert provider.await_count == 0
        rejected = await write(client, "POST", "/auth/signup", json=payload)
        assert rejected.status_code == 400
        assert rejected.json()["detail"] == "Complete a new reCAPTCHA challenge"
        payload["captcha"] = "expired-proof"
        expired = await write(client, "POST", "/auth/signup", json=payload)
        assert expired.status_code == 400
        assert expired.json()["detail"] == "Complete a new reCAPTCHA challenge"
        payload["captcha"] = "fresh-proof"
        assert (await write(client, "POST", "/auth/signup", json=payload)).status_code == 201


@pytest.mark.parametrize("site", ["", "6LeIxAcT-public-test"])
async def test_development_disallows_missing_or_test_captcha(monkeypatch, site):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "recaptcha_site_key", site)
    monkeypatch.setattr(settings, "recaptcha_secret_key", SecretStr("mock-secret" if site else ""))
    async with browser() as client:
        config = (await client.get(API + "/auth/csrf")).json()
        assert config["recaptcha_status"] == "unavailable"
        assert config["recaptcha_site_key"] == ""
        assert (
            await write(
                client,
                "POST",
                "/auth/signup",
                json={
                    "name": "Ada",
                    "email": f"{uuid4().hex}@example.com",
                    "password": "twelve characters",
                },
            )
        ).status_code == 503


@pytest.fixture
def google_config(monkeypatch):
    monkeypatch.setattr(settings, "google_client_id", "test-client")
    monkeypatch.setattr(settings, "google_client_secret", SecretStr("test-secret"))


async def test_google_start_does_not_require_recaptcha(google_config, monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "recaptcha_site_key", "test-site")
    monkeypatch.setattr(settings, "recaptcha_secret_key", SecretStr("test-captcha-secret"))
    async with browser() as client:
        assert (await client.post(API + "/auth/google/start", json={})).status_code == 403
        result = await write(client, "POST", "/auth/google/start", json={})
        assert result.status_code == 200
        assert urlsplit(result.json()["url"]).hostname == "accounts.google.com"
        login = await write(client, "POST", "/auth/login", json={"email": "test@example.com", "password": PASSWORD})
        assert login.status_code == 400
        assert login.json()["detail"] == "Complete the reCAPTCHA checkbox"


async def test_provider_validation(google_config, monkeypatch):
    monkeypatch.setattr(settings, "recaptcha_site_key", "test-site")
    monkeypatch.setattr(settings, "recaptcha_secret_key", SecretStr("test-captcha-secret"))
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk["kid"] = "test-key"
    clock = int(now().timestamp())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": settings.google_client_id,
        "sub": "test-subject",
        "iat": clock,
        "exp": clock + 60,
        "nonce": "expected-nonce",
        "email": "test@example.com",
        "email_verified": True,
    }
    captcha = {"success": True, "hostname": settings.recaptcha_hostname}

    def provider(request):
        if request.url.host == "oauth2.googleapis.com":
            assert parse_qs(request.content.decode())["code_verifier"] == ["verifier"]
            token = jwt.encode(claims, private, algorithm="RS256", headers={"kid": "test-key"})
            return httpx.Response(200, json={"id_token": token})
        if request.url.path.endswith("/certs"):
            return httpx.Response(200, json={"keys": [jwk]})
        assert request.url.path.endswith("/siteverify")
        assert parse_qs(request.content.decode())["response"] == ["checkbox-proof"]
        return httpx.Response(200, json=captcha)

    client = httpx.AsyncClient
    monkeypatch.setattr(
        google.httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(provider), **kw),
    )
    identity = await google.google_identity("code", "verifier", "expected-nonce")
    assert identity["sub"] == "test-subject"
    with pytest.raises(HTTPException, match="could not be verified"):
        await google.google_identity("code", "verifier", "wrong-nonce")
    claims["aud"] = "wrong-client"
    with pytest.raises(HTTPException, match="could not be verified"):
        await google.google_identity("code", "verifier", "expected-nonce")
    await google.verify_captcha("checkbox-proof")
    captcha["hostname"] = "other.example.com"
    with pytest.raises(HTTPException, match="new reCAPTCHA"):
        await google.verify_captcha("checkbox-proof")


async def callback(client, intent="login", destination="/dashboard", invalid_state=False, email=None):
    payload = {"intent": intent}
    if email is not None:
        payload["email"] = email
    if intent == "link":
        payload["flowengine_password"] = PASSWORD
    response = await write(client, "POST", "/auth/google/start", json=payload)
    assert response.status_code == 200
    url = urlsplit(response.json()["url"])
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "accounts.google.com",
        "/o/oauth2/v2/auth",
    )
    params = parse_qs(url.query)
    assert params["prompt"] == ["select_account"]
    assert params["redirect_uri"] == [settings.google_redirect_uri]
    assert params["code_challenge_method"] == ["S256"]
    assert params["nonce"]
    result = await client.get(
        API + "/auth/google/callback",
        params={
            "state": "wrong" if invalid_state else params["state"][0],
            "code": "provider-code",
        },
    )
    assert result.headers["location"] == settings.frontend_origin + destination


async def verify_google_signup(client, sender, email):
    await deliver_transactional_pending()
    messages = [message for message in sender if message[0] == email and "Verify" in message[1]]
    assert len(messages) == 1
    link = urlsplit(messages[0][2].split()[-1])
    assert link.path == "/verify-email"
    fragment = parse_qs(link.fragment)
    assert fragment["method"] == ["google"]
    payload = {"token": fragment["token"][0]}
    assert (await write(client, "POST", "/auth/verify-email", json=payload)).status_code == 200
    assert (await write(client, "POST", "/auth/verify-email", json=payload)).status_code == 400
    return await callback(client)


async def test_google_signup_login_and_explicit_linking(google_config, dedicated_sender, monkeypatch):
    email = f"google-{uuid4().hex}@gmail.com"
    identity = AsyncMock(
        return_value={
            "sub": uuid4().hex,
            "email": email,
            "email_verified": True,
            "given_name": "Grace",
            "picture": "https://example.com/avatar",
        }
    )
    monkeypatch.setattr(routes, "google_identity", identity)
    async with browser() as client, browser() as existing, browser() as other:
        await callback(client, destination="/login?google=failed", invalid_state=True)
        identity.assert_not_awaited()
        await callback(
            client,
            intent="signup",
            email="wrong@example.com",
            destination="/signup?google=email_mismatch",
        )
        await callback(client, intent="signup", email=email, destination="/login?google=check_email")
        assert (await client.get(API + "/auth/me")).status_code == 401
        await callback(client, destination="/login?google=check_email")
        await verify_google_signup(client, dedicated_sender, email)
        account = (await client.get(API + "/auth/me")).json()
        assert (
            account["name"] == "Grace" and account["google_linked"] and not account["has_password"]
        )
        assert account["avatar_preset"] is None and account["avatar_version"] is None
        cannot_unlink = await write(
            client, "POST", "/auth/google/unlink", json={"flowengine_password": PASSWORD}
        )
        assert cannot_unlink.status_code == 409
        assert "Set a FlowEngine password" in cannot_unlink.json()["detail"]
        await write(client, "POST", "/auth/logout")
        await callback(client)
        assert (await client.get(API + "/auth/me")).json()["id"] == account["id"]
        local_email = await create_account(
            existing, trusted=False, email=f"local-{uuid4().hex}@gmail.com"
        )
        local_id = UUID((await existing.get(API + "/auth/me")).json()["id"])
        async with Session.begin() as db:
            local = await db.get(User, local_id)
            local.verified = True
        identity.return_value = {"sub": uuid4().hex, "email": local_email, "email_verified": True}
        await callback(other, destination="/login?google=link_required")
        assert (await other.get(API + "/auth/me")).status_code == 401
        assert (
            await write(existing, "POST", "/auth/google/start", json={"intent": "link"})
        ).status_code == 403
        assert (
            await write(
                existing,
                "POST",
                "/auth/google/start",
                json={"intent": "link", "flowengine_password": NEW_PASSWORD},
            )
        ).status_code == 403
        started = await write(
            existing,
            "POST",
            "/auth/google/start",
            json={"intent": "link", "flowengine_password": PASSWORD},
        )
        assert started.status_code == 200
        state = parse_qs(urlsplit(started.json()["url"]).query)["state"][0]
        assert (
            await write(
                existing, "POST", "/auth/login", json={"email": local_email, "password": PASSWORD}
            )
        ).status_code == 200
        wrong_device = await existing.get(
            API + "/auth/google/callback", params={"state": state, "code": "provider-code"}
        )
        assert wrong_device.headers["location"].endswith("/settings?google=failed")
        assert not (await existing.get(API + "/auth/me")).json()["google_linked"]
        await callback(existing, "link", "/settings?google=linked")
        await callback(other)
        linked = (await other.get(API + "/auth/me")).json()
        assert (
            linked["email"] == local_email and linked["trusted_google"] and linked["has_password"]
        )
        unlink_payload = {"flowengine_password": PASSWORD}
        assert (
            await existing.post(API + "/auth/google/unlink", json=unlink_payload)
        ).status_code == 403
        bad_password = await write(
            existing, "POST", "/auth/google/unlink", json={"flowengine_password": NEW_PASSWORD}
        )
        assert bad_password.status_code == 403
        assert (
            await write(existing, "POST", "/auth/google/unlink", json=unlink_payload)
        ).status_code == 204
        assert (await other.get(API + "/auth/me")).status_code == 401
        assert (await existing.get(API + "/auth/me")).status_code == 401
        local_signin = await write(
            existing, "POST", "/auth/login", json={"email": local_email, "password": PASSWORD}
        )
        assert local_signin.status_code == 200
        assert local_signin.json()["id"] == str(local_id)
        assert not local_signin.json()["trusted_google"]
        assert not local_signin.json()["google_linked"]
        await callback(other, destination="/login?google=link_required")


async def test_third_party_google_email_and_google_only_signin(
    google_config, dedicated_sender, monkeypatch
):
    email = f"google-setup-{uuid4().hex}@example.com"
    identity = AsyncMock(return_value={"sub": uuid4().hex, "email": email, "email_verified": True})
    monkeypatch.setattr(routes, "google_identity", identity)
    async with browser() as client:
        await callback(client, destination="/signup?google=unsupported_email")
        assert (await client.get(API + "/auth/me")).status_code == 401

        identity.return_value["hd"] = "example.com"
        await callback(client, destination="/login?google=check_email")
        await verify_google_signup(client, dedicated_sender, email)
        account = (await client.get(API + "/auth/me")).json()
        assert account["google_linked"] and not account["has_password"]
        login = {"email": email, "password": NEW_PASSWORD}
        assert (await write(client, "POST", "/auth/login", json=login)).status_code == 401
        obsolete = await write(
            client, "POST", "/auth/forgot-password", json={"email": email, "method": "google"}
        )
        assert obsolete.status_code == 422
        assert (await client.get(API + "/auth/csrf")).json()["recovery_email"] is None


async def test_google_claim_creates_an_empty_account_for_a_reserved_unverified_address(
    google_config, dedicated_sender, monkeypatch
):
    email = f"claimed-{uuid4().hex}@gmail.com"
    monkeypatch.setattr(
        routes,
        "google_identity",
        AsyncMock(
            return_value={
                "sub": uuid4().hex,
                "email": email,
                "email_verified": True,
            }
        ),
    )
    async with browser() as original, browser() as claimant:
        await create_account(original, trusted=False, email=email)
        old_account = (await original.get(API + "/auth/me")).json()
        workspace = (await original.get(API + "/workspaces")).json()[0]["id"]
        await callback(claimant, destination="/login?google=check_email")
        await verify_google_signup(claimant, dedicated_sender, email)
        current = (await claimant.get(API + "/auth/me")).json()
        assert current["trusted_google"] and current["id"] != old_account["id"]
        assert (await claimant.get(API + "/workspaces/" + workspace)).status_code == 404
        assert (await original.get(API + "/auth/me")).status_code == 401
        assert (
            await write(
                original, "POST", "/auth/login", json={"email": email, "password": PASSWORD}
            )
        ).status_code == 401
