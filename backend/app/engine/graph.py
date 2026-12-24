from collections import defaultdict, deque
from dataclasses import dataclass

from app.engine.values import WorkflowError, bounded
from app.nodes.registry import REGISTRY, ports
from app.schemas.flows import Graph, GraphEdge, GraphNode


@dataclass(frozen=True)
class Plan:
    nodes: dict[str, GraphNode]
    incoming: dict[str, list[GraphEdge]]
    outgoing: dict[str, list[GraphEdge]]
    order: tuple[str, ...]


def compile_graph(graph: Graph):
    bounded(graph.model_dump(mode="json"), 384_000)
    nodes: dict[str, GraphNode] = {}
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for node in graph.nodes:
        if node.id in nodes:
            raise WorkflowError("Duplicate node ID")
        if (node.type, node.version) not in REGISTRY:
            raise WorkflowError(f"Unknown node type or version: {node.type} v{node.version}")
        nodes[node.id] = node
    ids, links = set(), set()
    for edge in graph.edges:
        connection = (edge.source, edge.sourceHandle, edge.target)
        if edge.id in ids or connection in links:
            raise WorkflowError("Duplicate connection")
        if edge.source not in nodes or edge.target not in nodes:
            raise WorkflowError("Every connection must reference two existing nodes")
        source, target = nodes[edge.source], nodes[edge.target]
        if edge.sourceHandle not in ports(REGISTRY[source.type, source.version], source.parameters):
            raise WorkflowError("Connection uses an unavailable output")
        if REGISTRY[target.type, target.version].trigger:
            raise WorkflowError("Trigger nodes cannot have incoming connections")
        ids.add(edge.id)
        links.add(connection)
        incoming[edge.target].append(edge)
        outgoing[edge.source].append(edge)
    indegree = {node_id: len(incoming[node_id]) for node_id in nodes}
    ready = deque(node_id for node_id, degree in indegree.items() if degree == 0)
    order = []
    while ready:
        node_id = ready.popleft()
        order.append(node_id)
        for edge in outgoing[node_id]:
            indegree[edge.target] -= 1
            if not indegree[edge.target]:
                ready.append(edge.target)
    if len(order) != len(nodes):
        raise WorkflowError("A workflow cannot contain a cycle")
    return Plan(nodes, dict(incoming), dict(outgoing), tuple(order))
