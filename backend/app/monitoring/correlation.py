from contextvars import ContextVar

from sqlalchemy import event, text
from sqlalchemy.orm import Session

request_id = ContextVar("request_id", default=None)


@event.listens_for(Session, "after_begin")
def set_database_correlation(_session, transaction, connection):
    current = request_id.get()
    if current and not transaction.nested and connection.dialect.name == "postgresql":
        connection.execute(
            text("SELECT set_config('flowengine.request_id', :correlation, true)"),
            {"correlation": current},
        )
