from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class QueueSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="FLOWENGINE_", extra="ignore")

    queue_namespace: str = Field(default="flowengine:execution", pattern=r"^[\w:-]{1,100}$")
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    global_concurrency: int = Field(default=24, ge=1, le=1000)
    workspace_concurrency: int = Field(default=6, ge=1, le=1000)
    heartbeat_seconds: float = Field(default=5, gt=0)
    heartbeat_expiration: int = Field(default=15, ge=3, le=300)
    task_lease_seconds: int = Field(default=20, ge=3, le=300)
    queue_backlog: int = Field(default=2000, ge=10, le=100000)
    execution_rate: int = Field(default=20, ge=1, le=5000)
    reconcile_seconds: int = Field(default=30, ge=1, le=600)
    execution_timeout: int = Field(default=86400, ge=10, le=2592000)
    shutdown_grace: int = Field(default=32, ge=0, le=300)

    @model_validator(mode="after")
    def validate_heartbeat(self):
        if self.heartbeat_seconds * 2 >= min(self.heartbeat_expiration, self.task_lease_seconds):
            raise ValueError("Heartbeat interval must fit at least twice within expiry and lease")
        return self


@lru_cache
def queue_settings():
    return QueueSettings()
