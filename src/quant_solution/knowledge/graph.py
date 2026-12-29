"""Permission-scoped dependency and relationship views over current notebook revisions."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from ..acquisition.permissions import Action
from .notebook import Notebook
from .records import DEPENDENCIES, RELATIONS, Entry, key


@dataclass(frozen=True)
class Walk:
    nodes: tuple[str, ...]
    edges: tuple[tuple[str, str, str], ...]
    boundary: tuple[str, ...]
    truncated: bool


def _adjacency(entries: dict[str, Entry]) -> dict[str, tuple[str, ...]]:
    return {k: tuple(t for t in e.claim.requires if t in entries) for k, e in entries.items()}


def _components(edges: dict[str, tuple[str, ...]]) -> tuple[tuple[str, ...], ...]:
    """Iterative Kosaraju pass for the dependency-free build."""
    inverse: dict[str, list[str]] = {k: [] for k in edges}
    for src, targets in edges.items():
        for target in targets:
            inverse.setdefault(target, []).append(src)
    seen: set[str] = set()
    order = []
    for root in edges:
        stack = [(root, False)]
        while stack:
            node, done = stack.pop()
            if done:
                order.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((k, False) for k in edges.get(node, ()))
    seen.clear()
    result = []
    for root in reversed(order):
        if root in seen:
            continue
        work = [root]
        members = []
        while work:
            node = work.pop()
            if node not in seen:
                members.append(node)
                seen.add(node)
                work.extend(inverse[node])
        if len(members) > 1 or root in edges.get(root, ()):
            result.append(tuple(sorted(members)))
    return tuple(sorted(result))


def cycle_groups(
    edges: dict[str, tuple[str, ...]], backend: str = "core"
) -> tuple[tuple[str, ...], ...]:
    """Cyclic components including self-loops. Target-only vertices are sinks."""
    if type(edges) is not dict or len(edges) > 16_384:
        raise ValueError("Expected a bounded adjacency mapping")
    edges = edges.copy()
    if (
        any(type(neighbors) is not tuple for neighbors in edges.values())
        or sum(len(neighbors) for neighbors in edges.values()) > 131_072
    ):
        raise ValueError("Expected at most 131072 directed edges in tuples")
    vertices = set()
    for src, neighbors in edges.items():
        vertices.add(key(src))
        vertices.update(key(n) for n in neighbors)
        if len(vertices) > 16_384:
            raise ValueError("Too many graph vertices")
    if backend == "core":
        return _components(edges)
    if backend != "networkx":
        raise ValueError("Expected core or networkx")
    try:
        import networkx as nx
    except ImportError:
        raise RuntimeError("Install the optional graph extra") from None
    graph = nx.DiGraph()
    graph.add_nodes_from(edges)
    graph.add_edges_from((a, b) for a, targets in edges.items() for b in targets)
    return tuple(
        sorted(
            tuple(sorted(group))
            for group in nx.strongly_connected_components(graph)
            if len(group) > 1 or any(graph.has_edge(k, k) for k in group)
        )
    )


def traverse(
    entries: dict[str, Entry],
    subject: str,
    *,
    depth: int = 3,
    limit: int = 100,
    reverse: bool = False,
    relations: frozenset[str] = DEPENDENCIES,
) -> Walk:
    if (
        type(depth) is not int
        or not 0 <= depth <= 32
        or type(limit) is not int
        or not 1 <= limit <= 512
        or type(reverse) is not bool
        or not isinstance(relations, frozenset)
        or not relations <= RELATIONS
    ):
        raise ValueError("Invalid graph window")
    if type(entries) is not dict or len(entries) > 4096:
        raise ValueError("Expected a bounded claim map")
    entries = entries.copy()
    if any(type(e) is not Entry or key(k) != e.claim.key for k, e in entries.items()):
        raise ValueError("A claim has an inconsistent key")
    if key(subject) not in entries:
        raise KeyError("Choose an accessible start node")
    outgoing: dict[str, list[tuple[str, str, str]]] = {k: [] for k in entries}
    for k, entry in entries.items():
        for link in entry.claim.links:
            if link.relation in relations:
                pivot = link.target if reverse else k
                if pivot in entries:
                    outgoing[pivot].append((k, link.relation, link.target))
    visited = {subject}
    pending = deque([(subject, 0)])
    boundary: set[str] = set()
    nodes = []
    edges = []
    truncated = False
    while pending:
        src, level = pending.popleft()
        nodes.append(src)
        for edge in sorted(outgoing[src]):
            neighbor = edge[0] if reverse else edge[2]
            if neighbor not in entries:
                boundary.add(neighbor)
                continue
            if neighbor not in visited:
                if level >= depth or len(visited) >= limit:
                    truncated = True
                    continue
                visited.add(neighbor)
                pending.append((neighbor, level + 1))
            edges.append(edge)
    return Walk(tuple(nodes), tuple(edges), tuple(sorted(boundary)), truncated)


class Graph:
    """Build a fresh authorized projection on each call. Traversal does not infer support."""

    def __init__(self, notebook: Notebook):
        self.notebook = notebook

    def _view(self) -> dict[str, Entry]:
        return {
            k: e for k, e in self.notebook.entries(Action.INDEX).items() if e.status != "revoked"
        }

    def _verify(self, entries: dict[str, Entry], generation: tuple[int, int]) -> None:
        if entries != self._view() or generation != self.notebook.generation():
            raise PermissionError("Graph changed during traversal")

    def walk(
        self,
        subject: str,
        *,
        depth: int = 3,
        limit: int = 100,
        reverse: bool = False,
        relations: frozenset[str] = DEPENDENCIES,
    ) -> Walk:
        generation = self.notebook.generation()
        entries = self._view()
        result = traverse(
            entries,
            subject,
            depth=depth,
            limit=limit,
            reverse=reverse,
            relations=relations,
        )
        self._verify(entries, generation)
        return result

    def cycles(self, *, backend: str = "core") -> tuple[tuple[str, ...], ...]:
        generation = self.notebook.generation()
        entries = self._view()
        result = cycle_groups(_adjacency(entries), backend)
        self._verify(entries, generation)
        return result
