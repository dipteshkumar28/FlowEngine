import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from test_accounts import API, PASSWORD, browser, create_account, write

from app.db.session import database, engine
from app.main import app


@pytest.mark.asyncio(loop_scope="session")
async def test_account_deletion_revokes_session_and_requires_confirmation():
    # Exercise database cascades inside a transaction that leaves no persisted deletion.
    async with engine.connect() as connection:
        transaction = await connection.begin()

        async def test_database():
            async with AsyncSession(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            ) as session:
                yield session

        app.dependency_overrides[database] = test_database
        try:
            async with browser() as client:
                email = await create_account(client, trusted=False)
                wrong = await write(
                    client,
                    "DELETE",
                    "/profile",
                    json={
                        "confirmation": "DELETE",
                        "password": "incorrect password",
                    },
                )
                assert wrong.status_code == 403
                assert (await client.get(API + "/auth/me")).json()["email"] == email
                deleted = await write(
                    client,
                    "DELETE",
                    "/profile",
                    json={
                        "confirmation": "DELETE",
                        "password": PASSWORD,
                    },
                )
                assert deleted.status_code == 204
                assert (await client.get(API + "/auth/me")).status_code == 401
                assert (
                    await write(
                        client,
                        "POST",
                        "/auth/login",
                        json={
                            "email": email,
                            "password": PASSWORD,
                        },
                    )
                ).status_code == 401
        finally:
            del app.dependency_overrides[database]
            await transaction.rollback()
