
import asyncio
from dataclasses import replace

from app.nodes.registry import REGISTRY
from app.workers.__main__ import serve


async def hold(context, _parameters):
    await asyncio.sleep(25)
    return context.input


REGISTRY["noop", 1] = replace(
    REGISTRY["noop", 1], executor=hold, asynchronous=True, timeout=29
)
asyncio.run(serve())
