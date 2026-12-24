import asyncio
import logging
from uuid import UUID

import asyncpg
from redis.exceptions import RedisError
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.core.redis import redis
from app.queue.config import queue_settings

logger = logging.getLogger("flowengine.live")


def topic(kind, identifier):
    return f"{queue_settings().queue_namespace}:live:{kind}:{identifier}"


async def bridge():
    dsn = (
        make_url(settings.database_url)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )
    while True:
        connection = None
        changes = set()
        signal = asyncio.Event()

        def notice(_connection, _pid, _channel, payload):
            kind, _, raw = payload.partition(":")
            if kind not in {"execution", "workflow", "inbox"}:
                return
            try:
                identifier = UUID(raw)
            except ValueError:
                return
            if len(changes) < 10_000:
                changes.add(topic(kind, identifier))
                signal.set()

        try:
            connection = await asyncpg.connect(dsn, timeout=4)
            await connection.add_listener("flowengine_live", notice)
            connection.add_termination_listener(lambda _: signal.set())
            while not connection.is_closed():
                await signal.wait()
                signal.clear()
                batch = tuple(changes)
                changes.clear()
                if batch:
                    try:
                        async with redis.pipeline(transaction=False) as commands:
                            for channel in batch:
                                commands.publish(channel, "changed")
                            await commands.execute()
                    except RedisError:
                        logger.warning("live Redis publication unavailable")
        except (asyncpg.PostgresError, OSError, TimeoutError):
            logger.warning("live PostgreSQL listener unavailable")
        finally:
            if connection and not connection.is_closed():
                connection.terminate()
        await asyncio.sleep(2)
