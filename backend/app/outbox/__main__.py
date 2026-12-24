from sqlalchemy import select

from app.db.session import Session
from app.engine.orchestrator import db_now
from app.models.distributed import TaskMessage
from app.queue.config import queue_settings
from app.queue.process import main
from app.queue.streams import Streams


async def dispatch(streams=None, maximum=50, execution_id=None):
    streams = streams or Streams()
    await streams.ensure_group()
    backlog = await streams.redis.xlen(streams.stream)
    async with Session.begin() as db:
        moment = await db_now(db)
        rows = await db.scalars(
            select(TaskMessage)
            .where(
                TaskMessage.published_at.is_(None),
                TaskMessage.execution_id == execution_id if execution_id is not None else True,
                TaskMessage.available_at <= moment,
                (TaskMessage.topic == "dead")
                if backlog >= queue_settings().queue_backlog
                else True,
            )
            .order_by(TaskMessage.available_at, TaskMessage.id)
            .limit(maximum)
            .with_for_update(skip_locked=True)
        )
        batch = []
        for row in rows:
            if row.topic == "task" and backlog >= queue_settings().queue_backlog:
                continue
            batch.append(row)
            backlog += row.topic == "task"
        if not batch:
            return 0
        values = await streams.publish_batch(batch)
        for row, value in zip(batch, values, strict=True):
            row.stream_id = value.decode() if isinstance(value, bytes) else value
            row.published_at = moment
        return len(batch)


if __name__ == "__main__":
    main(dispatch, interval=0.3, role="dispatcher")
