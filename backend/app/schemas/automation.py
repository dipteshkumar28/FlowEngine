from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from pydantic import Field, StringConstraints, model_validator

from app.schemas.accounts import Payload
from app.schemas.flows import Identifier, Version

Mode = Literal["ONCE", "DAILY", "WEEKLY", "MONTHLY", "INTERVAL", "CRON"]
Provider = Literal["EMAIL", "FILE", "DATABASE", "POLLING", "GITHUB"]


class ScheduleData(Payload):
    environment: Literal["TEST", "PRODUCTION"] = "TEST"
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    mode: Mode
    timezone: str = Field(default="UTC", max_length=80)
    starts_at: datetime | None = None
    time: str = Field(default="09:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    weekday: int = Field(default=1, ge=0, le=6)
    day: int = Field(default=1, ge=1, le=31)
    interval: int = Field(default=300, ge=10, le=2592000)
    cron: str = Field(default="0 9 * * *", max_length=100)
    missed: Literal["SKIP", "LATEST", "CATCH_UP"] = "LATEST"
    overlap: Literal["ALLOW", "SKIP", "QUEUE"] = "SKIP"
    version: Version | None = None
    trigger_node: Identifier | None = None
    input: object = None
    enabled: bool = True
    provider: Provider | None = None
    provider_config: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_schedule(self):
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Choose an IANA time zone") from exc
        if self.starts_at is not None and self.starts_at.tzinfo is None:
            wall = self.starts_at
            candidate = wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
            if candidate.astimezone(zone).replace(tzinfo=None) != wall:
                raise ValueError("Starts at is outside the chosen time zone's valid local times")
            self.starts_at = candidate
        if self.mode == "ONCE" and not self.starts_at:
            raise ValueError("One-time schedules require a start datetime")
        if self.mode == "CRON" and (
            len(self.cron.split()) != 5 or not croniter.is_valid(self.cron)
        ):
            raise ValueError("Provide a valid five-field cron expression")
        if self.provider and self.mode != "INTERVAL":
            raise ValueError("Polling providers require an interval")
        if self.provider and self.interval < 30:
            raise ValueError("Provider polling requires intervals of at least 30 seconds")
        return self


class WebhookData(Payload):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    auth: Literal["HMAC", "GITHUB", "BEARER"] = "HMAC"
    version: Version | None = None
    trigger_node: Identifier | None = None
    production: bool = False
    test: bool = True
    response_seconds: int = Field(default=0, ge=0, le=5)
    required_fields: list[Identifier] = Field(default_factory=list, max_length=30)


class SignalData(Payload):
    name: Identifier
    key: Identifier
    data: object = None


class RuntimeUpdate(Payload):
    revision: int = Field(ge=0)
    variables: dict


class Redrive(Payload):
    node_id: Identifier
    confirm_side_effect: bool = False
