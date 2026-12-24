from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, SecretStr, StringConstraints, model_validator

from app.schemas.accounts import Payload

Mode = Literal["TEST", "PRODUCTION"]
Kind = Literal[
    "API_KEY", "BEARER", "BASIC", "OAUTH", "SMTP", "IMAP", "FTP", "SFTP", "AWS", "DATABASE"
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Secret = Annotated[SecretStr, Field(min_length=1, max_length=4096)]


class CredentialCreate(Payload):
    name: Name
    mode: Mode
    kind: Kind
    destination: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    project_id: UUID | None = None
    workflow_id: UUID | None = None
    secrets: dict[str, Secret] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def require_scope(self):
        if (self.project_id is None) == (self.workflow_id is None):
            raise ValueError("Choose one project or workflow")
        return self


class CredentialUpdate(Payload):
    name: Name


class CredentialRotate(Payload):
    secrets: dict[str, Secret] | None = Field(default=None, min_length=1, max_length=8)
