import re

from fastapi import HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.security import digest

redis = Redis.from_url(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
WINDOW_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


def client_ip(request: Request):
    return request.client.host if request.client else "unknown"


async def limit(request: Request, operation: str, maximum: int = 10, identity: str = ""):
    bucket = digest(identity.casefold() if identity else client_ip(request))
    key = f"flowengine:rate:{operation}:{bucket}"
    try:
        count = await redis.eval(WINDOW_SCRIPT, 1, key, 300)
        if count > maximum:
            retry = max(await redis.ttl(key), 1)
            raise HTTPException(429, "Try again later", headers={"Retry-After": str(retry)})
    except RedisError as exc:
        raise HTTPException(503, "Authentication is temporarily unavailable") from exc


def clean_agent(request: Request):
    return re.sub(r"[\x00-\x1f\x7f]", "", request.headers.get("user-agent", ""))[:512]
