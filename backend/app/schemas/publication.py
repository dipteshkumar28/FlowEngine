from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.schemas.accounts import Payload
from app.schemas.flows import Version


class AssignmentData(Payload):
    assignee_id: UUID
    notify_gmail: bool = False


class ReviewData(Payload):
    action: Literal["SUBMIT", "COMMENT", "APPROVE", "REJECT", "PUBLISH", "ACTIVATE", "DEACTIVATE"]
    version: Version | None = None
    review_id: UUID | None = None
    notify_gmail: bool = False
    comment: Annotated[str, StringConstraints(max_length=2000)] = Field(default="")
