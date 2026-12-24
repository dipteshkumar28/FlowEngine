from redis.exceptions import ResponseError

from app.core.redis import redis
from app.queue.config import queue_settings

GROUP = "workers"


class Streams:
    def __init__(self, connection=redis, namespace=None):
        self.redis = connection
        root = namespace or queue_settings().queue_namespace
        self.stream = f"{root}:tasks"
        self.dead_letters = f"{root}:dead"

    async def ensure_group(self):
        try:
            await self.redis.xgroup_create(self.stream, GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def entry(self, message):
        stream = self.dead_letters if message.topic == "dead" else self.stream
        fields = {
            "execution": str(message.execution_id),
            "node": message.node_id,
            "generation": str(message.generation),
            "event": str(message.id),
        }
        return stream, fields

    async def publish(self, message):
        return await self.redis.xadd(*self.entry(message))

    async def publish_batch(self, messages):
        # An uncertain Redis result leaves the outbox unpublished. Replays are fenced by PostgreSQL.
        async with self.redis.pipeline(transaction=False) as commands:
            for message in messages:
                commands.xadd(*self.entry(message))
            # PostgreSQL also retains the dead letters. Bound the Redis diagnostic copy.
            commands.xtrim(self.dead_letters, maxlen=5000, approximate=True)
            results = await commands.execute()
        return results[:-1]

    async def contains(self, message):
        if not message.stream_id:
            return False
        entries = await self.redis.xrange(self.stream, message.stream_id, message.stream_id)
        if not entries:
            return False
        fields = entries[0][1]
        event = fields.get(b"event", fields.get("event"))
        return event in (str(message.id), str(message.id).encode())

    async def read(self, consumer, count):
        response = await self.redis.xreadgroup(
            GROUP,
            consumer,
            {self.stream: ">"},
            count=count,
            block=1000,
        )
        return response[0][1] if response else []

    async def pending(self):
        return await self.redis.xpending(self.stream, GROUP)

    async def reclaim(self, consumer, cursor, count, idle_ms):
        result = await self.redis.xautoclaim(
            self.stream, GROUP, consumer, idle_ms, cursor, count=count
        )
        return result[0], result[1]

    async def acknowledge(self, message_id):
        # This stream has a single group. Preserve all unread and pending entries.
        async with self.redis.pipeline(transaction=True) as commands:
            commands.xack(self.stream, GROUP, message_id)
            commands.xdel(self.stream, message_id)
            await commands.execute()
