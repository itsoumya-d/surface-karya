"""Data-lineage / metadata-asset Generative UI surface.

An agent emits a lineage graph spec -- data assets as nodes (type, owner, tags) and
directed ``source -> target`` edges -- and this module validates it before anything is
rendered: oversized graphs are rejected before traversal, and duplicate ids, unknown
asset types, missing owners, dangling or self-referencing edges and cycles are reported
with stable issue codes instead of being guessed at. A valid graph renders to the
runtime's own surface envelope (scored by ``verify_output``) and to Mermaid flowchart
text, and supports upstream/downstream impact analysis.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .agent_handoff_mcp import McpToolDescriptor
from .verify_repair import verify_output

ASSET_TYPES: Tuple[str, ...] = ("dataset", "table", "view", "column", "pipeline", "model", "dashboard", "report")
MAX_LINEAGE_NODES = 200
MAX_LINEAGE_EDGES = 500
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

LINEAGE_MCP_TOOL = McpToolDescriptor("render_lineage_surface", ("nodes", "edges"), "mcp:read")


class LineageSpecError(ValueError):
    """Raised when rendering or querying a lineage graph that did not pass validation."""


@dataclass(frozen=True)
class LineageNode:
    node_id: str
    asset_type: str
    name: str
    owner: str
    tags: Tuple[str, ...] = ()


@dataclass(frozen=True)
class LineageEdge:
    source: str
    target: str
    process: Optional[str] = None


@dataclass(frozen=True)
class LineageIssue:
    code: str
    detail: str


@dataclass(frozen=True)
class LineageReport:
    passed: bool
    nodes: Tuple[LineageNode, ...]
    edges: Tuple[LineageEdge, ...]
    issues: Tuple[LineageIssue, ...]
    cycle: Tuple[str, ...]
    layers: Tuple[Tuple[str, ...], ...]

    @property
    def issue_codes(self) -> Tuple[str, ...]:
        return tuple(sorted({i.code for i in self.issues}))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _find_cycle(node_ids: List[str], adjacency: Dict[str, List[str]]) -> Tuple[str, ...]:
    """Iterative three-colour DFS; returns the first cycle found as ``(a, b, ..., a)``."""
    state: Dict[str, int] = {n: 0 for n in node_ids}  # 0 unvisited, 1 on stack, 2 done
    for start in node_ids:
        if state[start]:
            continue
        path: List[str] = [start]
        iters = [iter(adjacency[start])]
        state[start] = 1
        while iters:
            nxt = next(iters[-1], None)
            if nxt is None:
                state[path.pop()] = 2
                iters.pop()
            elif state[nxt] == 1:
                return tuple(path[path.index(nxt):] + [nxt])
            elif state[nxt] == 0:
                state[nxt] = 1
                path.append(nxt)
                iters.append(iter(adjacency[nxt]))
    return ()


def _layers(node_ids: List[str], adjacency: Dict[str, List[str]]) -> Tuple[Tuple[str, ...], ...]:
    """Kahn topological sort grouped into left-to-right layers (sources first)."""
    indegree = {n: 0 for n in node_ids}
    for targets in adjacency.values():
        for t in targets:
            indegree[t] += 1
    frontier = sorted(n for n in node_ids if indegree[n] == 0)
    layers: List[Tuple[str, ...]] = []
    while frontier:
        layers.append(tuple(frontier))
        nxt = set()
        for n in frontier:
            for t in adjacency[n]:
                indegree[t] -= 1
                if indegree[t] == 0:
                    nxt.add(t)
        frontier = sorted(nxt)
    return tuple(layers)


def validate_lineage_spec(
    spec: Mapping[str, Any],
    *,
    max_nodes: int = MAX_LINEAGE_NODES,
    max_edges: int = MAX_LINEAGE_EDGES,
) -> LineageReport:
    """Validate an agent-emitted lineage spec ``{"nodes": [...], "edges": [...]}``."""

    def _fail(*issues: LineageIssue) -> LineageReport:
        return LineageReport(False, (), (), tuple(issues), (), ())

    if not isinstance(spec, Mapping):
        return _fail(LineageIssue("spec_shape", "Lineage spec must be a JSON object with 'nodes' and 'edges'"))
    raw_nodes, raw_edges = spec.get("nodes"), spec.get("edges", [])
    if not isinstance(raw_nodes, list) or not raw_nodes or not isinstance(raw_edges, list):
        return _fail(LineageIssue("spec_shape", "'nodes' must be a non-empty list and 'edges' a list"))
    oversized = []
    if len(raw_nodes) > max_nodes:
        oversized.append(LineageIssue("too_many_nodes", f"{len(raw_nodes)} nodes exceeds limit {max_nodes}; paginate or filter the graph"))
    if len(raw_edges) > max_edges:
        oversized.append(LineageIssue("too_many_edges", f"{len(raw_edges)} edges exceeds limit {max_edges}; paginate or filter the graph"))
    if oversized:
        return _fail(*oversized)

    issues: List[LineageIssue] = []
    nodes: Dict[str, LineageNode] = {}
    for idx, raw in enumerate(raw_nodes):
        if not isinstance(raw, Mapping) or not _text(raw.get("id")) or not _text(raw.get("name")):
            issues.append(LineageIssue("invalid_node", f"nodes[{idx}] needs a non-empty 'id' and 'name'"))
            continue
        node_id, asset_type = _text(raw["id"]), _text(raw.get("type")).lower()
        if node_id in nodes:
            issues.append(LineageIssue("duplicate_node", f"Node id {node_id!r} is declared more than once"))
            continue
        if asset_type not in ASSET_TYPES:
            issues.append(LineageIssue("unknown_asset_type", f"Node {node_id!r} has type {raw.get('type')!r}; expected one of {list(ASSET_TYPES)}"))
        owner = _text(raw.get("owner"))
        if not owner:
            issues.append(LineageIssue("missing_owner", f"Node {node_id!r} has no owner; governance requires one"))
        tags = raw.get("tags", [])
        if not isinstance(tags, list) or not all(_text(t) for t in tags):
            issues.append(LineageIssue("invalid_tags", f"Node {node_id!r} tags must be a list of non-empty strings"))
            tags = []
        nodes[node_id] = LineageNode(node_id, asset_type, _text(raw["name"]), owner, tuple(sorted({_text(t) for t in tags})))

    edges: List[LineageEdge] = []
    seen_edges = set()
    adjacency: Dict[str, List[str]] = {n: [] for n in nodes}
    for idx, raw in enumerate(raw_edges):
        src = _text(raw.get("source")) if isinstance(raw, Mapping) else ""
        dst = _text(raw.get("target")) if isinstance(raw, Mapping) else ""
        if not src or not dst:
            issues.append(LineageIssue("invalid_edge", f"edges[{idx}] needs a non-empty 'source' and 'target'"))
            continue
        missing = [ref for ref in (src, dst) if ref not in nodes]
        if missing:
            issues.append(LineageIssue("dangling_edge", f"edges[{idx}] {src!r} -> {dst!r} references unknown node(s) {missing}"))
            continue
        if src == dst:
            issues.append(LineageIssue("self_loop", f"edges[{idx}] links {src!r} to itself"))
            continue
        if (src, dst) in seen_edges:
            issues.append(LineageIssue("duplicate_edge", f"edges[{idx}] {src!r} -> {dst!r} is declared more than once"))
            continue
        seen_edges.add((src, dst))
        adjacency[src].append(dst)
        edges.append(LineageEdge(src, dst, _text(raw.get("process")) or None))

    node_ids = sorted(nodes)
    for n in node_ids:
        adjacency[n].sort()
    cycle = _find_cycle(node_ids, adjacency)
    if cycle:
        issues.append(LineageIssue("cycle", "Lineage must be acyclic; found " + " -> ".join(cycle)))
    layers = () if cycle else _layers(node_ids, adjacency)
    return LineageReport(not issues, tuple(nodes[n] for n in node_ids), tuple(edges), tuple(issues), cycle, layers)


def _require_valid(report: LineageReport) -> None:
    if not report.passed:
        raise LineageSpecError(f"Refusing to use an invalid lineage graph: {list(report.issue_codes)}")


def impact_analysis(report: LineageReport, node_id: str, direction: str = "downstream") -> Tuple[str, ...]:
    """Return every asset reachable from ``node_id`` (BFS order), e.g. what breaks if it changes."""
    _require_valid(report)
    if direction not in ("downstream", "upstream"):
        raise ValueError("direction must be 'downstream' or 'upstream'")
    graph: Dict[str, List[str]] = {n.node_id: [] for n in report.nodes}
    if node_id not in graph:
        raise LineageSpecError(f"Unknown node id {node_id!r}")
    for e in report.edges:
        a, b = (e.source, e.target) if direction == "downstream" else (e.target, e.source)
        graph[a].append(b)
    seen, order, queue = {node_id}, [], deque([node_id])
    while queue:
        for nxt in sorted(graph[queue.popleft()]):
            if nxt not in seen:
                seen.add(nxt)
                order.append(nxt)
                queue.append(nxt)
    return tuple(order)


def render_lineage_envelope(
    report: LineageReport, surface_id: str, title: str, confidence_score: float = 1.0
) -> Dict[str, Any]:
    """Render a valid graph as the runtime's ``chart`` surface envelope (layers drive left-to-right layout)."""
    _require_valid(report)
    return {
        "surface_id": surface_id,
        "component_type": "chart",
        "title": title,
        "status": "READY",
        "confidence_score": confidence_score,
        "props": {
            "chart_kind": "lineage_dag",
            "nodes": [
                {"id": n.node_id, "type": n.asset_type, "name": n.name, "owner": n.owner, "tags": list(n.tags)}
                for n in report.nodes
            ],
            "edges": [{"source": e.source, "target": e.target, "process": e.process} for e in report.edges],
            "layers": [list(layer) for layer in report.layers],
        },
    }


def _mermaid_label(text: str) -> str:
    text = _CONTROL_CHARS.sub(" ", text)
    return text.replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")


def render_lineage_mermaid(report: LineageReport) -> str:
    """Render a valid graph as Mermaid flowchart text with injection-safe ids and labels."""
    _require_valid(report)
    alias = {n.node_id: f"n{i}" for i, n in enumerate(report.nodes)}
    lines = ["flowchart LR"]
    for n in report.nodes:
        lines.append(f'    {alias[n.node_id]}["{_mermaid_label(n.name)}<br/>{n.asset_type}, owner: {_mermaid_label(n.owner)}"]')
    for e in report.edges:
        arrow = f'-->|"{_mermaid_label(e.process)}"|' if e.process else "-->"
        lines.append(f"    {alias[e.source]} {arrow} {alias[e.target]}")
    return "\n".join(lines) + "\n"


def lineage_tool_call(args: Mapping[str, Any]) -> Dict[str, Any]:
    """MCP handler for ``LINEAGE_MCP_TOOL``: validate, render and score a lineage surface."""
    report = validate_lineage_spec(args)
    if not report.passed:
        return {"ok": False, "issues": [{"code": i.code, "detail": i.detail} for i in report.issues]}
    envelope = render_lineage_envelope(report, _text(args.get("surface_id")) or "lineage", _text(args.get("title")) or "Data lineage")
    return {"ok": True, "surface": envelope, "ui_score": verify_output(envelope).score, "mermaid": render_lineage_mermaid(report)}
