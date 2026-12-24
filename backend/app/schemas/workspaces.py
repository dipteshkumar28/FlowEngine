from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.accounts import AccountEmail, Name, Payload, Token

Role = Literal["ADMIN", "EDITOR", "VIEWER"]
ScopedRole = Literal["EDITOR", "VIEWER"]


class WorkspaceFields(Payload):
    name: Name
    description: str = Field(default="", max_length=500)


class WorkspaceCreate(WorkspaceFields):
    kind: Literal["PERSONAL", "COMPANY"] = "PERSONAL"


class WorkflowCreate(WorkspaceFields):
    project_id: UUID | None = None


class Transfer(Payload):
    user_id: UUID


class MemberRole(Payload):
    role: Role | None


class GrantRole(Payload):
    role: ScopedRole


class InviteCreate(Payload):
    delivery: Literal["SYSTEM", "GMAIL", "IN_APP"] = "SYSTEM"
    email: AccountEmail
    scope: Literal["WORKSPACE", "PROJECT", "WORKFLOW"]
    role: Role
    target_ids: list[UUID] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def validate_scope(self):
        if self.scope == "WORKSPACE":
            if self.target_ids:
                raise ValueError("Workspace invitations have no resource targets")
        elif self.role == "ADMIN" or not self.target_ids:
            raise ValueError("Select resources and assign Editor or Viewer")
        elif self.scope == "WORKFLOW" and len(self.target_ids) != 1:
            raise ValueError("Select one workflow")
        if len(set(self.target_ids)) != len(self.target_ids):
            raise ValueError("Select each resource once")
        return self


class InviteProof(Payload):
    token: Token | None = None
    invitation_id: UUID | None = None

    @model_validator(mode="after")
    def one_proof(self):
        if (self.token is None) == (self.invitation_id is None):
            raise ValueError("Provide one invitation reference")
        return self


class InviteDecision(InviteProof):
    decision: Literal["ACCEPT", "DECLINE"]
