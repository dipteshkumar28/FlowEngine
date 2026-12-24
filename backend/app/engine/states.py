from app.engine.values import WorkflowError
from app.models.account import now

RUN_TRANSITIONS = {
    "QUEUED": {
        "RUNNING",
        "WAITING",
        "PAUSING",
        "PAUSED",
        "CANCELLING",
        "CANCELLED",
        "SUCCEEDED",
        "FAILED",
        "TIMED_OUT",
    },
    "RUNNING": {"WAITING", "PAUSING", "CANCELLING", "SUCCEEDED", "FAILED", "TIMED_OUT"},
    "PAUSING": {"PAUSED", "CANCELLING", "FAILED", "SUCCEEDED", "TIMED_OUT"},
    "PAUSED": {"QUEUED", "CANCELLING", "CANCELLED"},
    "WAITING": {"RUNNING", "PAUSING", "CANCELLING", "SUCCEEDED", "FAILED", "TIMED_OUT"},
    "FAILED": {"QUEUED"},
    "CANCELLING": {"CANCELLED"},
}
RUN_TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"}
TASK_TRANSITIONS = {
    "PENDING": {"RUNNING", "WAITING", "SKIPPED", "CANCELLED"},
    "RUNNING": {"PENDING", "SUCCEEDED", "FAILED", "FAILED_CONTINUED", "CANCELLED"},
    "WAITING": {"SUCCEEDED", "FAILED", "FAILED_CONTINUED", "CANCELLED"},
    "FAILED": {"PENDING"},
    "SKIPPED": {"PENDING"},
    "CANCELLED": {"PENDING"},
}
TASK_ACTIVE = {"PENDING", "RUNNING", "WAITING"}


def transition(record, status, rules, terminal):
    if status not in rules.get(record.status, ()):
        raise WorkflowError(f"Cannot transition from {record.status} to {status}")
    if status == "RUNNING" and not record.started_at:
        record.started_at = now()
    if status in terminal:
        record.finished_at = now()
    record.status = status


def run_state(run, status):
    transition(run, status, RUN_TRANSITIONS, RUN_TERMINAL)


def task_state(task, status):
    transition(
        task,
        status,
        TASK_TRANSITIONS,
        {"SUCCEEDED", "FAILED", "FAILED_CONTINUED", "SKIPPED", "CANCELLED"},
    )
