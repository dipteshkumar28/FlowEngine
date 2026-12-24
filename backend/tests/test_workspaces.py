import asyncio
import re
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from test_accounts import API, PASSWORD, browser, create_account, write

from app.api import invitations
from app.core.config import settings
from app.db.session import Session
from app.models.account import User, now
from app.models.workspace import Invitation, ProjectGrant, WorkflowVersion, WorkspaceEvent

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def workspace(client, name="Northwind"):
    result = await write(client, "POST", "/workspaces", json={"name": name, "kind": "COMPANY"})
    assert result.status_code == 201, result.text
    assert result.json()["role"] == "OWNER"
    return "/workspaces/" + result.json()["id"]


async def resource(client, root, kind, name, **fields):
    result = await write(client, "POST", f"{root}/{kind}", json={"name": name, **fields})
    assert result.status_code == 201, result.text
    return result.json()


async def get(client, path):
    return await client.get(API + path)


async def invite(owner, root, email, scope, role="VIEWER", targets=()):
    result = await write(
        owner,
        "POST",
        root + "/invitations",
        json={
            "email": email,
            "scope": scope,
            "role": role,
            "target_ids": list(targets),
            "delivery": "IN_APP",
        },
    )
    assert result.status_code == 201, result.text
    assert result.json()["status"] == "PENDING" and "token_digest" not in result.json()
    return result.json(), result.json()["invitation_url"].split("#token=")[1]


async def decision(employee, token, choice="ACCEPT"):
    return await write(
        employee,
        "POST",
        "/invitations/decision",
        json={
            "token": token,
            "decision": choice,
        },
    )


@pytest.mark.parametrize("owner_google", [False, True])
@pytest.mark.parametrize("recipient_google", [False, True])
async def test_registered_accounts_collaborate_without_email(owner_google, recipient_google):
    async with browser() as owner, browser() as recipient, browser() as stranger:
        await create_account(owner, trusted=owner_google)
        recipient_email = await create_account(
            recipient, trusted=recipient_google
        )
        await create_account(stranger, trusted=False)
        root = await workspace(owner)
        invitation, token = await invite(owner, root, recipient_email, "WORKSPACE")
        assert (await decision(stranger, token)).status_code == 404
        assert (await get(recipient, root)).status_code == 404
        payload = {"email": recipient_email, "scope": "WORKSPACE", "role": "VIEWER", "delivery": "IN_APP"}
        assert (await write(owner, "POST", root + "/invitations", json=payload)).status_code == 409
        notices = (await get(recipient, "/notifications")).json()
        assert notices["unread"] > 0
        assert any(item["resource_id"] == invitation["id"] for item in notices["items"])
        proof = {"invitation_id": invitation["id"], "decision": "ACCEPT"}
        if not owner_google and not recipient_google:
            recipient_id = UUID((await get(recipient, "/auth/me")).json()["id"])
            stranger_id = UUID((await get(stranger, "/auth/me")).json()["id"])
            replacement = f"changed-{uuid4().hex}@example.com"
            async with Session.begin() as db:
                await db.execute(update(User).where(User.id == recipient_id).values(email=replacement))
                await db.execute(update(User).where(User.id == stranger_id).values(email=recipient_email))
            payload["email"] = replacement
            assert (await write(stranger, "POST", "/invitations/decision", json=proof)).status_code == 404
        assert (await write(recipient, "POST", "/invitations/decision", json=proof)).json()["status"] == "ACCEPTED"
        assert (await get(recipient, root)).json()["role"] == "VIEWER"
        assert (await write(owner, "POST", root + "/invitations", json=payload)).status_code == 409


async def test_workflow_share_hides_project_and_other_tenants():
    async with browser() as owner, browser() as guest, browser() as stranger:
        await create_account(owner)
        guest_email = await create_account(guest)
        await create_account(stranger)
        root = await workspace(owner)
        foreign = await workspace(stranger, "Private company")
        project = await resource(owner, root, "projects", "Confidential folder")
        hidden = await resource(
            owner, root, "workflows", "Another workflow", project_id=project["id"]
        )
        shared = await resource(
            owner, root, "workflows", "Shared workflow", project_id=project["id"]
        )
        outside = await resource(stranger, foreign, "projects", "Other tenant")
        assert (
            await write(
                owner,
                "POST",
                root + "/workflows",
                json={
                    "name": "Invalid",
                    "project_id": outside["id"],
                },
            )
        ).status_code == 404
        assert (await get(stranger, root)).status_code == 404
        assert (await write(stranger, "PATCH", root, json={"name": "Altered"})).status_code == 404

        _, token = await invite(owner, root, guest_email, "WORKFLOW", "EDITOR", [shared["id"]])
        assert (await decision(stranger, token)).status_code == 404
        assert (await decision(guest, token)).json()["status"] == "ACCEPTED"
        assert (await decision(guest, token)).status_code == 404
        view = (await get(guest, root)).json()
        assert view["role"] is None and view["projects"] == []
        assert [flow["id"] for flow in view["workflows"]] == [shared["id"]]
        assert view["workflows"][0]["project_id"] is None
        assert len((await get(guest, "/workspaces")).json()) == 2
        assert (await get(guest, root + "/workflows/" + hidden["id"])).status_code == 404
        assert (await get(guest, foreign + "/workflows/" + shared["id"])).status_code == 404
        assert (await get(guest, root + "/projects/" + project["id"])).status_code == 404
        assert (await get(guest, root + "/members")).status_code == 404
        assert (await get(guest, root + "/activity")).status_code == 404
        assert (
            await write(
                guest,
                "PATCH",
                root + "/workflows/" + shared["id"],
                json={
                    "name": "Edited shared workflow",
                },
            )
        ).status_code == 200
        assert (await get(guest, root + "/workflows/" + shared["id"])).json()["version"] == 1
        async with Session() as db:
            with pytest.raises(IntegrityError):
                await db.execute(
                    update(WorkflowVersion)
                    .where(
                        WorkflowVersion.workflow_id == UUID(shared["id"]),
                    )
                    .values(definition={"nodes": [{"id": "mutated"}]})
                )
            await db.rollback()
            denied = await db.scalar(
                select(WorkspaceEvent.id)
                .where(
                    WorkspaceEvent.workspace_id.is_(None), WorkspaceEvent.action == "access.denied"
                )
                .limit(1)
            )
            assert denied
        guest_id = (await get(guest, "/auth/me")).json()["id"]
        grant = root + f"/members/{guest_id}/workflows/{shared['id']}"
        assert (await write(owner, "DELETE", grant)).status_code == 204
        assert (await get(guest, root)).status_code == 404
        assert len((await get(guest, "/workspaces")).json()) == 1


async def test_invitation_lifecycle_expiry_and_delivery_retry():
    async with browser() as owner, browser() as guest:
        await create_account(owner)
        email = await create_account(guest)
        root = await workspace(owner)
        first, old_token = await invite(owner, root, email, "WORKSPACE")
        key = root + "/invitations/" + first["id"]
        resent = await write(owner, "POST", key + "/resend?delivery=IN_APP")
        token = resent.json()["invitation_url"].split("#token=")[1]
        assert token != old_token and (await decision(guest, old_token)).status_code == 404
        assert (await decision(guest, token, "DECLINE")).json()["status"] == "DECLINED"
        assert (await decision(guest, token, "DECLINE")).status_code == 404

        expiring, token = await invite(owner, root, email, "WORKSPACE")
        async with Session() as db:
            await db.execute(
                update(Invitation)
                .where(Invitation.id == UUID(expiring["id"]))
                .values(expires_at=now() - timedelta(seconds=10))
            )
            await db.commit()
        assert (await decision(guest, token)).status_code == 410
        assert (await get(owner, root + "/invitations")).json()[0]["status"] == "EXPIRED"

        revoked, token = await invite(owner, root, email, "WORKSPACE")
        assert (
            await write(owner, "DELETE", root + "/invitations/" + revoked["id"])
        ).status_code == 204
        assert (await decision(guest, token)).status_code == 404

        disabled = await write(
            owner,
            "POST",
            root + "/invitations",
            json={
                "email": email,
                "scope": "WORKSPACE",
                "role": "VIEWER",
            },
        )
        assert disabled.json()["status"] == "PENDING"
        assert disabled.json()["email_delivery"] == "DISABLED"
        assert "invitation_url" not in disabled.json()
        recovered = await write(
            owner,
            "POST",
            root + "/invitations/" + disabled.json()["id"] + "/resend?delivery=IN_APP",
        )
        assert recovered.json()["email_delivery"] == "NOT_REQUESTED"
        assert (
            await decision(guest, recovered.json()["invitation_url"].split("#token=")[1])
        ).status_code == 200


async def test_ownership_admin_limits_and_deletion():
    async with browser() as owner, browser() as admin, browser() as viewer:
        await create_account(owner)
        admin_email = await create_account(admin)
        viewer_email = await create_account(viewer)
        root = await workspace(owner)
        _, token = await invite(owner, root, admin_email, "WORKSPACE", "ADMIN")
        assert (await decision(admin, token)).status_code == 200
        _, token = await invite(admin, root, viewer_email, "WORKSPACE")
        assert (await decision(viewer, token)).status_code == 200
        admin_id = (await get(admin, "/auth/me")).json()["id"]
        viewer_id = (await get(viewer, "/auth/me")).json()["id"]
        assert (
            await write(admin, "PATCH", root + "/members/" + admin_id, json={"role": "ADMIN"})
        ).status_code == 404
        assert (
            await write(admin, "PATCH", root + "/members/" + viewer_id, json={"role": "ADMIN"})
        ).status_code == 404
        assert (await write(viewer, "DELETE", root)).status_code == 404
        assert (await write(admin, "DELETE", root)).status_code == 404
        assert (await write(owner, "POST", root + "/ownership", json={"user_id": admin_id})).json()[
            "role"
        ] == "ADMIN"
        assert (await get(admin, root)).json()["role"] == "OWNER"
        assert (await write(owner, "DELETE", root)).status_code == 404
        project = await resource(admin, root, "projects", "Temporary folder")
        flow = await resource(
            admin, root, "workflows", "Temporary workflow", project_id=project["id"]
        )
        assert (
            await write(admin, "DELETE", root + "/projects/" + project["id"])
        ).status_code == 204
        assert (await get(viewer, root + "/workflows/" + flow["id"])).status_code == 404
        assert (await write(admin, "DELETE", root + "/members/" + viewer_id)).status_code == 204
        assert (await get(viewer, root)).status_code == 404
        assert (await write(admin, "DELETE", root)).status_code == 204
        assert (await get(owner, root)).status_code == 404
        assert (await get(admin, root)).status_code == 404


async def test_project_scopes_and_concurrent_limit():
    async with browser() as owner, browser() as employee:
        await create_account(owner)
        email = await create_account(employee)
        root = await workspace(owner)
        projects = [await resource(owner, root, "projects", f"Project {n}") for n in range(11)]
        workflow_entry = await resource(
            owner, root, "workflows", "Draft", project_id=projects[0]["id"]
        )
        workflow_path = root + "/workflows/" + workflow_entry["id"]
        _, token = await invite(
            owner, root, email, "PROJECT", targets=[entry["id"] for entry in projects[:9]]
        )
        assert (await decision(employee, token)).status_code == 200
        assert (await get(employee, workflow_path)).status_code == 200
        assert (
            await write(employee, "PATCH", workflow_path, json={"name": "Unauthorized"})
        ).status_code == 404
        assert (await get(employee, root + "/projects/" + projects[9]["id"])).status_code == 404
        user_id = (await get(employee, "/auth/me")).json()["id"]
        base = root + f"/members/{user_id}/projects/"
        assert (
            await write(owner, "PUT", base + projects[0]["id"], json={"role": "EDITOR"})
        ).status_code == 204
        assert (
            await write(employee, "PATCH", workflow_path, json={"name": "Allowed edit"})
        ).status_code == 200

        _, extra_token = await invite(owner, root, email, "PROJECT", targets=[projects[9]["id"]])
        responses = await asyncio.gather(
            decision(employee, extra_token),
            write(owner, "PUT", base + projects[10]["id"], json={"role": "EDITOR"}),
        )
        assert sorted(response.status_code for response in responses) in ([200, 409], [204, 409])
        assert len((await get(employee, root)).json()["projects"]) == 10
        assert len((await get(owner, root)).json()["projects"]) == 11
        assigned = {project["id"] for project in (await get(employee, root)).json()["projects"]}
        remaining = next(project["id"] for project in projects if project["id"] not in assigned)
        with pytest.raises(IntegrityError, match="at most 10 project assignments"):
            async with Session.begin() as db:
                db.add(ProjectGrant(
                    workspace_id=UUID(root.rsplit("/", 1)[1]), user_id=UUID(user_id),
                    project_id=UUID(remaining), role="VIEWER",
                ))


async def test_personal_workspace_lifecycle_and_company_owner_account_guard():
    async with browser() as owner:
        await create_account(owner)
        workspaces = (await get(owner, "/workspaces")).json()
        assert len(workspaces) == 1
        assert workspaces[0]["kind"] == "PERSONAL" and workspaces[0]["role"] == "OWNER"
        personal = "/workspaces/" + workspaces[0]["id"]
        edited = await write(
            owner,
            "PATCH",
            personal,
            json={
                "name": "Private lab",
                "description": "My experiments",
            },
        )
        assert edited.status_code == 200 and edited.json()["description"] == "My experiments"
        additional = await write(
            owner, "POST", "/workspaces", json={"name": "Additional workspace", "kind": "PERSONAL"}
        )
        assert additional.status_code == 201 and additional.json()["role"] == "OWNER"
        assert (await write(owner, "DELETE", personal)).status_code == 204
        assert (await get(owner, personal)).status_code == 404
        replacement = await write(
            owner, "POST", "/workspaces", json={"name": "New personal", "kind": "PERSONAL"}
        )
        assert replacement.status_code == 201 and replacement.json()["id"] != workspaces[0]["id"]
        company = await workspace(owner)
        delete = await write(
            owner, "DELETE", "/profile", json={"confirmation": "DELETE", "password": PASSWORD}
        )
        assert delete.status_code == 409
        assert (await get(owner, company)).json()["role"] == "OWNER"
        assert (await get(owner, "/auth/me")).status_code == 200


@pytest.mark.parametrize("identity", ["demo", "unverified", "email", "google"])
async def test_workspace_creation_permissions(identity, monkeypatch):
    email = f"workspace-{uuid4().hex}@example.com"
    if identity == "demo":
        monkeypatch.setattr(settings, "disposable_demo_emails", email)
    async with browser() as creator, browser() as stranger:
        await create_account(creator, trusted=identity == "google", email=email)
        await create_account(stranger)
        me = (await get(creator, "/auth/me")).json()
        if identity == "email":
            async with Session.begin() as db:
                user = await db.get(User, UUID(me["id"]))
                user.verified = True
        me = (await get(creator, "/auth/me")).json()
        assert me["can_create_company_workspace"] is True
        assert me["can_collaborate"] is True

        spaces = (await get(creator, "/workspaces")).json()
        assert len(spaces) == 1 and spaces[0]["role"] == "OWNER"
        created = await write(creator, "POST", "/workspaces", json={"name": "Private lab"})
        assert created.status_code == 201
        path = "/workspaces/" + created.json()["id"]
        assert created.json()["kind"] == "PERSONAL" and created.json()["role"] == "OWNER"
        assert (await get(creator, path)).json()["role"] == "OWNER"
        assert (await get(stranger, path)).status_code == 404

        for space in (await get(creator, "/workspaces")).json():
            assert (await write(creator, "DELETE", "/workspaces/" + space["id"])).status_code == 204
        assert (await get(creator, "/workspaces")).json() == []
        first = await write(creator, "POST", "/workspaces", json={"name": "First workspace"})
        assert first.status_code == 201 and first.json()["role"] == "OWNER"
        company = await write(
            creator, "POST", "/workspaces", json={"name": "Company", "kind": "COMPANY"}
        )
        assert company.status_code == 201 and company.json()["role"] == "OWNER"
        company_path = "/workspaces/" + company.json()["id"]
        assert company.json() in (await get(creator, "/workspaces")).json()
        assert (await get(creator, company_path)).json()["role"] == "OWNER"
        assert (await get(stranger, company_path)).status_code == 404
        await resource(creator, company_path, "projects", "Company project")


async def test_workspace_creation_retries_are_scoped_to_the_owner():
    async with browser() as first, browser() as retry, browser() as second:
        email = await create_account(first, trusted=False)
        assert (
            await write(retry, "POST", "/auth/login", json={"email": email, "password": PASSWORD})
        ).status_code == 200
        await create_account(second)
        payload = {"name": "Shared display name"}
        headers = {"Idempotency-Key": str(uuid4())}
        results = await asyncio.gather(
            *(write(client, "POST", "/workspaces", json=payload, headers=headers)
              for client in (first, retry, second))
        )
        assert [result.status_code for result in results] == [201, 201, 201]
        original, replay, other = [result.json() for result in results]
        assert original == replay and original["role"] == other["role"] == "OWNER"
        assert original["id"] != other["id"] and original["slug"] != other["slug"]
        assert original["name"] == other["name"]
        assert len([space for space in (await get(first, "/workspaces")).json()
                    if space["name"] == payload["name"]]) == 1
        assert (await get(second, "/workspaces/" + original["id"])).status_code == 404
        conflict = await write(
            first, "POST", "/workspaces", json={"name": "Different"}, headers=headers
        )
        assert conflict.status_code == 409 and "request has already been used" in conflict.json()["detail"]


async def test_pending_invitation_cannot_be_redeemed_and_revoke_wins_delivery_race(monkeypatch):
    async with browser() as owner, browser() as recipient:
        await create_account(owner)
        email = await create_account(recipient)
        root = await workspace(owner)
        delivery_started, finish_delivery = asyncio.Event(), asyncio.Event()
        captured = {}

        async def slow_delivery(_sender, _email, _subject, body, _identifier):
            captured["token"] = re.search(r"#token=([\w-]{43})", body).group(1)
            delivery_started.set()
            await finish_delivery.wait()

        monkeypatch.setattr(invitations, "email_delivery_state", lambda: "available")
        monkeypatch.setattr(invitations.GmailSender, "deliver", slow_delivery)
        pending = asyncio.create_task(
            write(
                owner,
                "POST",
                root + "/invitations",
                json={
                    "email": email,
                    "scope": "WORKSPACE",
                    "role": "VIEWER",
                },
            )
        )
        try:
            await asyncio.wait_for(delivery_started.wait(), timeout=5)
            result = (await get(owner, root + "/invitations")).json()[0]
            assert result["status"] == "PENDING"
            assert (await decision(recipient, captured["token"])).status_code == 409
            assert (
                await write(owner, "DELETE", root + "/invitations/" + result["id"])
            ).status_code == 204
        finally:
            finish_delivery.set()
            response = await pending
        assert response.json()["status"] == "REVOKED"
        assert (await decision(recipient, captured["token"])).status_code == 404
