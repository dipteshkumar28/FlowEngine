import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pyvips import Image
from sqlalchemy import text

from app import main
from app.core.config import settings
from app.core.security import ACCESS, REFRESH
from app.db.session import Session, engine
from app.main import app
from app.models.account import DeviceSession, User, now
from app.services.recovery import TRUST_COOKIE

pytestmark = pytest.mark.asyncio(loop_scope="session")
API = "/api/v1"
BROWSER_HEADERS = {"Origin": settings.frontend_origin}
PASSWORD = "local integration password"
NEW_PASSWORD = "another local integration password"


def browser(agent="FlowEngine tests", *, loopback=False):
    address = uuid4().bytes
    test_ip = "127.0.0.1" if loopback else f"198.{18 + address[0] % 2}.{address[1]}.{address[2]}"
    return AsyncClient(
        transport=ASGITransport(app=app, client=(test_ip, 51000)),
        base_url="https://localhost",
        headers={**BROWSER_HEADERS, "User-Agent": agent},
    )


async def write(client, method, route, **kwargs):
    csrf = (await client.get(API + "/auth/csrf")).json()["token"]
    headers = {**kwargs.pop("headers", {}), "X-CSRF-Token": csrf}
    return await client.request(method, API + route, headers=headers, **kwargs)


async def create_account(client, *, trusted=True, email=None):
    email = email or f"test-{uuid4().hex}@example.com"
    assert (
        await write(
            client,
            "POST",
            "/auth/signup",
            json={
                "name": "Ada",
                "email": email,
                "password": PASSWORD,
                "confirmation": PASSWORD,
            },
        )
    ).status_code == 201
    payload = {"email": email, "password": PASSWORD}
    response = await write(client, "POST", "/auth/login", json=payload)
    assert response.status_code == 200
    assert not response.json()["verified"]
    assert "httponly" in str(response.headers.get_list("set-cookie")).lower()
    if trusted:
        # Downstream workspace tests need a previously Google-verified actor.
        async with Session.begin() as db:
            user = await db.get(User, UUID(response.json()["id"]))
            user.verified = True
            user.google_sub = uuid4().hex
            user.google_verified_email = user.email
    return email


async def test_infrastructure_health():
    async with browser() as client:
        assert (await client.get("/health/live")).json() == {"status": "ok"}
        response = await client.get("/health/ready")
        assert response.json() == {
            "status": "ok",
            "postgres": "ok",
            "redis": "ok",
            "email_delivery": "disabled",
        }


async def test_readiness_rejects_pre_migration_account_schema(monkeypatch):
    async with engine.connect() as connection:
        await connection.execute(
            text("CREATE TEMP TABLE users AS SELECT * FROM public.users WITH NO DATA")
        )
        await connection.execute(
            text("ALTER TABLE pg_temp.users DROP COLUMN google_verified_email")
        )

        @asynccontextmanager
        async def connect():
            yield connection

        monkeypatch.setattr(main, "engine", SimpleNamespace(connect=connect))
        async with browser() as client:
            response = await client.get("/health/ready")
        assert response.status_code == 503
        assert response.json()["detail"]["postgres"] == "unavailable"


@pytest.mark.parametrize("domain", ["demo.test", "example.com"])
async def test_manual_signup_immediate_login_and_concurrent_duplicate(domain):
    email = f"demo-{uuid4().hex}@{domain}"
    data = {"name": "Ada", "email": email, "password": PASSWORD}
    async with browser() as first, browser() as second:
        for bad_fields in (
            {"email": "not-an-email"},
            {"password": "shortpwd"},
            {"password": "password123"},
            {"password": chr(233) * 37},
        ):
            assert (
                await write(first, "POST", "/auth/signup", json={**data, **bad_fields})
            ).status_code == 422
        results = await asyncio.gather(
            write(first, "POST", "/auth/signup", json=data),
            write(second, "POST", "/auth/signup", json={**data, "email": email.upper()}),
        )
        assert sorted(result.status_code for result in results) == [201, 409]
        account = await write(
            first, "POST", "/auth/login", json={"email": email.upper(), "password": PASSWORD}
        )
        assert account.status_code == 200
        assert account.json()["email"] == email
        assert not account.json()["verified"]
        assert not account.json()["trusted_google"]
        assert (await first.get(API + "/auth/me")).status_code == 200
        assert (await first.get(API + "/workspaces")).json()[0]["kind"] == "PERSONAL"


async def test_local_email_check_reports_existing_and_missing_without_starting_recovery(monkeypatch):
    from app.api import auth

    async def verify_captcha(token):
        assert token == "checkbox-proof"

    async with browser(loopback=True) as client, browser() as password_user:
        known = await create_account(client, email=f"google-{uuid4().hex}@gmail.com")
        unverified = await create_account(
            password_user, trusted=False, email=f"password-{uuid4().hex}@gmail.com"
        )
        missing = f"absent-{uuid4().hex}@example.com"
        monkeypatch.setattr(settings, "app_env", "development")
        monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
        payload = {"email": known, "captcha": "checkbox-proof"}
        existing = await write(client, "POST", "/auth/forgot-password", json=payload)
        absent = await write(
            client, "POST", "/auth/forgot-password", json={**payload, "email": missing}
        )
        unknown_to_google = await write(
            client, "POST", "/auth/forgot-password", json={**payload, "email": unverified}
        )
        assert existing.status_code == 200
        assert existing.json() == {"message": "Verified Google account. Reset email is unavailable."}
        assert unknown_to_google.status_code == 200
        assert unknown_to_google.json() == {"recovery_key_required": True}
        assert absent.status_code == 404 and absent.json() == {"detail": "Email does not exist"}
        assert not client.cookies.get(TRUST_COOKIE)
        assert (await client.get(API + "/auth/csrf")).json()["recovery_email"] is None
        assert (await client.post(API + "/auth/reset-password")).status_code == 403
        assert (await client.post(API + "/auth/reset-password/verify")).status_code == 403
        assert (await client.get(API + "/auth/me")).status_code == 200


async def test_local_demo_reset_accepts_single_use_key_in_new_browser(monkeypatch):
    from app.api import auth

    async def verify_captcha(_token):
        return None

    email = f"demo-{uuid4().hex}@sandbox.demo.test"
    monkeypatch.setattr(settings, "disposable_demo_emails", email)
    async with browser() as owner, browser(loopback=True) as fresh:
        await create_account(owner, trusted=False, email=email)
        assert (await owner.get(API + "/auth/me")).json()["is_demo"]
        key = await write(owner, "POST", "/profile/demo-recovery-key", json={"password": PASSWORD})
        assert key.status_code == 200
        monkeypatch.setattr(settings, "app_env", "development")
        monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
        reset = {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD}
        check = await write(fresh, "POST", "/auth/forgot-password", json={"email": email})
        assert check.json() == {"demo_key_required": True}
        assert (await write(fresh, "POST", "/auth/reset-password", json=reset)).status_code == 400
        proof = {"token": key.json()["key"]}
        assert (await write(fresh, "POST", "/auth/reset-password/verify", json=proof)).status_code == 200
        assert (await write(owner, "POST", "/auth/reset-password/verify", json=proof)).status_code == 400
        assert (await write(fresh, "POST", "/auth/reset-password", json=reset)).status_code == 200
        assert (await write(fresh, "POST", "/auth/reset-password", json=reset)).status_code == 400
        assert (await owner.get(API + "/auth/me")).status_code == 401
        login = await write(fresh, "POST", "/auth/login", json={"email": email, "password": NEW_PASSWORD})
        assert login.status_code == 200


async def test_local_password_recovery_key_is_bound_to_the_existing_account(monkeypatch):
    from app.api import auth

    async def verify_captcha(_token):
        return None

    async with browser() as owner, browser(loopback=True) as fresh, browser() as remote:
        email = await create_account(owner, trusted=False, email=f"password-{uuid4().hex}@gmail.com")
        google_email = await create_account(remote)
        assert (
            await write(remote, "POST", "/profile/recovery-key", json={"password": PASSWORD})
        ).status_code == 404
        assert (
            await write(owner, "POST", "/profile/recovery-key", json={"password": NEW_PASSWORD})
        ).status_code == 403
        key = await write(owner, "POST", "/profile/recovery-key", json={"password": PASSWORD})
        assert key.status_code == 200

        monkeypatch.setattr(settings, "app_env", "development")
        monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
        check = await write(fresh, "POST", "/auth/forgot-password", json={"email": email})
        assert check.json() == {"recovery_key_required": True}
        passwords = {"password": NEW_PASSWORD, "confirmation": NEW_PASSWORD}
        assert (await write(fresh, "POST", "/auth/reset-password", json=passwords)).status_code == 400

        reset = {**passwords, "email": email, "recovery_key": key.json()["key"]}
        misdirected = await write(
            fresh, "POST", "/auth/reset-password", json={**reset, "email": google_email}
        )
        assert misdirected.status_code == 400
        assert (await write(remote, "POST", "/auth/reset-password", json=reset)).status_code == 400
        assert (await write(fresh, "POST", "/auth/reset-password", json=reset)).status_code == 200
        assert (await write(fresh, "POST", "/auth/reset-password", json=reset)).status_code == 400
        assert (await owner.get(API + "/auth/me")).status_code == 401
        login = await write(fresh, "POST", "/auth/login", json={"email": email, "password": NEW_PASSWORD})
        assert login.status_code == 200 and not login.json()["verified"]


@pytest.mark.parametrize("mode", ["development", "production"])
async def test_public_email_check_does_not_disclose_existing_accounts(monkeypatch, mode):
    from app.api import auth

    async def verify_captcha(_token):
        return None

    async with browser() as client:
        registered = await create_account(client)
        monkeypatch.setattr(settings, "app_env", mode)
        monkeypatch.setattr(auth, "verify_captcha", verify_captcha)
        first = await write(client, "POST", "/auth/forgot-password", json={"email": registered})
        second = await write(
            client, "POST", "/auth/forgot-password", json={"email": "absent@example.com"}
        )
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()


async def test_profile_theme_image_remote_and_all_device_logout():
    async with browser("Laptop") as client, browser("Phone") as remote:
        email = await create_account(client)
        assert (await client.patch(API + "/profile", json={"name": "No CSRF"})).status_code == 403
        assert (
            await write(
                client,
                "PATCH",
                "/profile",
                headers={"Origin": "https://other.example"},
                json={"name": "No cross-origin write"},
            )
        ).status_code == 403
        updated = await write(client, "PATCH", "/profile", json={"name": "Ada Lovelace"})
        assert updated.json()["name"] == "Ada Lovelace"
        for theme in ("light", "dark", "system", "dark"):
            result = await write(
                client,
                "PUT",
                "/profile/preferences",
                json={
                    "theme": theme,
                    "notify_security": False,
                    "notify_product": True,
                },
            )
            assert result.json()["theme"] == theme
        assert (
            await write(client, "PUT", "/profile/avatar/preset", json={"preset": "ocean"})
        ).json()["avatar_preset"] == "ocean"
        raw = Image.black(40, 30).new_from_image([0, 128, 128]).pngsave_buffer()
        uploaded = await write(
            client,
            "PUT",
            "/profile/avatar/image",
            content=raw,
            headers={"Content-Type": "image/png"},
        )
        assert uploaded.json()["avatar_version"]
        avatar = await client.get(API + "/profile/avatar/image")
        assert avatar.headers["content-type"] == "image/webp"
        output = Image.webpload_buffer(avatar.content)
        assert (output.width, output.height) == (256, 256)
        assert (await write(client, "PUT", "/profile/avatar/preset", json={"preset": None})).json()[
            "avatar_version"
        ] is None
        assert (await client.get(API + "/profile/avatar/image")).status_code == 404

        assert (
            await write(remote, "POST", "/auth/login", json={"email": email, "password": PASSWORD})
        ).json()["theme"] == "dark"
        devices = (await client.get(API + "/auth/sessions")).json()
        phone = next(device for device in devices if device["user_agent"] == "Phone")
        assert len(devices) == 2 and not phone["current"]
        assert remote.cookies.get(ACCESS)
        assert (await write(client, "DELETE", "/auth/sessions/" + phone["id"])).status_code == 204
        assert (await remote.get(API + "/auth/me")).status_code == 401
        assert (await write(remote, "POST", "/auth/refresh")).status_code == 401
        assert (await write(client, "POST", "/auth/sessions/logout-all")).status_code == 204
        assert (await client.get(API + "/auth/me")).status_code == 401


async def test_refresh_replay_and_current_device_logout():
    async with browser() as client, browser() as replay:
        email = await create_account(client)
        original = client.cookies.get(REFRESH)
        assert (await write(client, "POST", "/auth/refresh")).status_code == 200
        assert client.cookies.get(REFRESH) != original
        replay.cookies.set(REFRESH, original)
        assert (await write(replay, "POST", "/auth/refresh")).status_code == 401
        assert (await client.get(API + "/auth/me")).status_code == 401
        assert (await write(client, "POST", "/auth/refresh")).status_code == 401
        assert not (await client.get(API + "/auth/csrf")).json()["has_session"]
        assert (
            await write(client, "POST", "/auth/login", json={"email": email, "password": PASSWORD})
        ).status_code == 200
        access = client.cookies.get(ACCESS)
        assert (await write(client, "POST", "/auth/logout")).status_code == 204
        replay.cookies.set(ACCESS, access)
        assert (await replay.get(API + "/auth/me")).status_code == 401


async def test_expired_session_clears_stale_cookies():
    async with browser() as client:
        await create_account(client)
        identifier = UUID(client.cookies.get(REFRESH).split(".", 1)[0])
        async with Session.begin() as db:
            device = await db.get(DeviceSession, identifier)
            device.expires_at = now() - timedelta(seconds=1)
        assert (await client.get(API + "/auth/me")).status_code == 401
        assert (await write(client, "POST", "/auth/refresh")).status_code == 401
        assert not (await client.get(API + "/auth/csrf")).json()["has_session"]


async def test_password_change_revokes_other_devices_and_email_change(monkeypatch):
    from app.email import delivery

    messages = []

    class TestSender:
        async def send(self, *message):
            messages.append(message)

    monkeypatch.setattr(delivery, "email_sender", TestSender)
    async with browser() as client, browser() as remote:
        email = await create_account(client, trusted=False)
        assert (
            await write(remote, "POST", "/auth/login", json={"email": email, "password": PASSWORD})
        ).status_code == 200
        assert (
            await write(
                client,
                "POST",
                "/profile/password",
                json={
                    "current_password": PASSWORD,
                    "password": NEW_PASSWORD,
                },
            )
        ).status_code == 200
        assert (await remote.get(API + "/auth/me")).status_code == 401
        assert (await client.get(API + "/auth/me")).status_code == 200
        new_email = f"test-{uuid4().hex}@example.com"
        assert (
            await write(
                client,
                "POST",
                "/profile/email",
                json={
                    "email": new_email,
                    "password": NEW_PASSWORD,
                },
            )
        ).status_code == 202
        assert (await client.get(API + "/auth/me")).json()["email"] == email
        assert messages[-1][0] == new_email
        token = parse_qs(urlsplit(messages[-1][2].split()[-1]).fragment)["token"][0]
        assert (
            await write(remote, "POST", "/auth/confirm-email-change", json={"token": token})
        ).status_code == 200
        assert (await client.get(API + "/auth/me")).status_code == 401
        assert (
            await write(
                client, "POST", "/auth/login", json={"email": new_email, "password": NEW_PASSWORD}
            )
        ).json()["email"] == new_email


async def test_login_is_rate_limited_by_email():
    email = f"rate-{uuid4().hex}@example.com"
    async with browser() as attacker, browser() as other_address:
        for _ in range(10):
            rejected = await write(
                attacker,
                "POST",
                "/auth/login",
                json={
                    "email": email,
                    "password": PASSWORD,
                },
            )
            assert rejected.status_code == 401
        limited = await write(
            other_address,
            "POST",
            "/auth/login",
            json={
                "email": email,
                "password": PASSWORD,
            },
        )
        assert limited.status_code == 429
        assert 0 < int(limited.headers["Retry-After"]) <= 300
