import asyncio
import logging
import signal

from sqlalchemy.exc import DBAPIError

from app.core.redis import redis
from app.db.session import engine
from app.monitoring.metrics import pulse

logger = logging.getLogger("flowengine.runtime")


def shutdown_event():
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for item in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(item, stopped.set)
        except NotImplementedError:
            signal.signal(item, lambda *_: loop.call_soon_threadsafe(stopped.set))
    return stopped


async def pause(stop, seconds):
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        return


async def periodic(operation, interval=1, role=None):
    stop = shutdown_event()
    clock = asyncio.get_running_loop().time
    next_pulse = 0
    try:
        while not stop.is_set():
            ok = True
            try:
                await operation()
            except DBAPIError as exc:
                ok = False
                logger.error(
                    "runtime_tick_failed role=%s error=%s sqlstate=%s",
                    role, type(exc).__name__, getattr(exc.orig, "sqlstate", None),
                )
            except Exception as exc:
                ok = False
                logger.error("runtime_tick_failed role=%s error=%s", role, type(exc).__name__)
            if role and (clock() >= next_pulse or not ok):
                await pulse(role, ok)
                next_pulse = clock() + 5
            await pause(stop, interval)
    finally:
        await redis.aclose()
        await engine.dispose()


def main(operation, interval=1, role=None):
    logging.basicConfig(level=logging.INFO)
    asyncio.run(periodic(operation, interval, role))
