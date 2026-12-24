from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.schemas.accounts import Name, Payload

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]{1,96}$")]
Version = Annotated[int, Field(ge=1, le=100000000)]


class Position(Payload):
    x: float = Field(ge=-100000, le=100000)
    y: float = Field(ge=-100000, le=100000)


class NodeSettings(Payload):
    timeout: int | None = Field(default=None, ge=1, le=30)
    retries: int = Field(default=0, ge=0, le=2)
    on_error: Literal["FAIL", "CONTINUE"] = "FAIL"


class GraphNode(Payload):
    id: Identifier
    type: Identifier
    version: int = Field(default=1, ge=1, le=1000)
    label: str = Field(default="", max_length=100)
    position: Position
    parameters: dict = Field(default_factory=dict)
    credential_test_id: UUID | None = None
    credential_production_id: UUID | None = None
    mock_response: object = None
    settings: NodeSettings = Field(default_factory=NodeSettings)


class GraphEdge(Payload):
    id: Identifier
    source: Identifier
    target: Identifier
    sourceHandle: Identifier = "main"


class Graph(Payload):
    nodes: list[GraphNode] = Field(default_factory=list, max_length=100)
    edges: list[GraphEdge] = Field(default_factory=list, max_length=250)
    variables: dict = Field(default_factory=dict)


class SaveGraph(Payload):
    base_version: Version
    graph: Graph


class DuplicateWorkflow(Payload):
    name: Name


class StartRun(Payload):
    mode: Literal["TEST", "PRODUCTION"] = "TEST"
    version: Version | None = None
    trigger: Literal["MANUAL", "FORM", "EVENT", "ERROR"] = "MANUAL"
    node_id: Identifier | None = None
    input: object = None


class TestNode(Payload):
    graph: Graph
    node_id: Identifier
    input: object = None


class RunControl(Payload):
    action: Literal["PAUSE", "RESUME", "CANCEL"]
