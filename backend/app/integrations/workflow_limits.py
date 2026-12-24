import hashlib

from redis.exceptions import RedisError
from sqlalchemy.dialects.postgresql import insert

from app.core.redis import redis
from app.db.session import Session
from app.engine.values import RetryableWorkflowError, WorkflowError
from app.models.utility import BusinessExecutionKey

WINDOW = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return current
"""


# Conservative application budgets per credential and minute; provider limits can be lower.
PROVIDER_BUDGETS = {
    "slack": 35,
    "notion": 120,
    "telegram": 25,
    "twilio": 30,
    "stripe": 60,
    "gmail-send": 20,
    "whatsapp-business": 30,
}


async def integration_quota(provider, identity):
    try:
        key = f"flowengine:integration-limit:{provider}:{identity}"
        if await redis.eval(WINDOW, 1, key, 60) > PROVIDER_BUDGETS.get(provider, 90):
            raise RetryableWorkflowError("Integration request budget reached")
    except RedisError as exc:
        raise RetryableWorkflowError(
            "Integration rate limiting is temporarily unavailable"
        ) from exc


async def gate(node, mode, workflow_id, execution_id, params):
    key = params["key"]
    if not isinstance(key, str) or not 1 <= len(key.encode()) <= 512:
        raise WorkflowError("Enter a non-empty key of at most 512 bytes")
    digest = hashlib.sha256(key.encode()).hexdigest()
    if node.type == "rate-limit":
        count, interval = params["limit"], params["window_seconds"]
        if not 1 <= count <= 10_000 or not 1 <= interval <= 86_400:
            raise WorkflowError("Choose a valid rate limit and time window")
        bucket = f"flowengine:workflow-limit:{workflow_id}:{mode}:{node.id}:{digest}"
        try:
            return await redis.eval(WINDOW, 1, bucket, interval) <= count
        except RedisError as exc:
            raise RetryableWorkflowError("Workflow rate limit is temporarily unavailable") from exc
    if execution_id is None:
        return True
    async with Session.begin() as db:
        await db.execute(
            insert(BusinessExecutionKey)
            .values(
                workflow_id=workflow_id,
                mode=mode,
                node_id=node.id,
                key=digest,
                execution_id=execution_id,
            )
            .on_conflict_do_nothing()
        )
        entry = await db.get(BusinessExecutionKey, (workflow_id, mode, node.id, digest))
        return entry.execution_id == execution_id
