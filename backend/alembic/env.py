import asyncio

from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import context
from app.core.config import settings
from app.models.automation import Schedule
from app.models.gmail import GmailAccount
from app.models.mail import TransactionalMail
from app.models.monitoring import Notification
from app.models.publication import WorkflowReview
from app.models.utility import BusinessExecutionKey
from app.models.vault import Credential

metadata = Schedule.metadata
assert Notification.metadata is metadata
assert TransactionalMail.metadata is metadata
assert (
    WorkflowReview.metadata
    is Credential.metadata
    is GmailAccount.metadata
    is BusinessExecutionKey.metadata
    is metadata
)


def run_migrations(connection):
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_online():
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=settings.database_url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_online())
