from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter

from app.schemas.automation import ScheduleData


def cron_expression(config):
    minute, hour = reversed(config.time.split(":"))
    return {
        "DAILY": f"{minute} {hour} * * *",
        "WEEKLY": f"{minute} {hour} * * {config.weekday}",
        "MONTHLY": f"{minute} {hour} {config.day} * *",
        "CRON": config.cron,
    }[config.mode]


def next_occurrence(config: ScheduleData, after: datetime):
    if config.mode == "ONCE":
        return config.starts_at if config.starts_at > after else None
    if config.mode == "INTERVAL":
        if config.starts_at is None:
            return after + timedelta(seconds=config.interval)
        base = config.starts_at.astimezone(UTC)
        if base > after:
            return base
        return base + timedelta(
            seconds=config.interval * (int((after - base).total_seconds()) // config.interval + 1)
        )
    zone = ZoneInfo(config.timezone)
    local = after.astimezone(zone).replace(tzinfo=None)
    iterator = croniter(cron_expression(config), local, max_years_between_matches=10)
    for _ in range(180):
        try:
            wall = iterator.get_next(datetime)
        except CroniterBadDateError:
            return None
        # Choose the first occurrence of a repeated local time and skip spring-forward gaps.
        candidate = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if candidate.astimezone(zone).replace(tzinfo=None) == wall and candidate > after:
            return candidate
    return None


def preview(config, now, limit=5):
    result = []
    point = now
    for _ in range(limit):
        point = next_occurrence(config, point)
        if point is None:
            break
        result.append(point)
    return result


def previous_calendar_occurrence(config: ScheduleData, instant: datetime):
    zone = ZoneInfo(config.timezone)
    local = instant.astimezone(zone).replace(tzinfo=None) + timedelta(microseconds=1)
    iterator = croniter(cron_expression(config), local, max_years_between_matches=10)
    for _ in range(180):
        try:
            wall = iterator.get_prev(datetime)
        except CroniterBadDateError:
            return None
        candidate = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
        if candidate.astimezone(zone).replace(tzinfo=None) == wall and candidate <= instant:
            return candidate
    return None
