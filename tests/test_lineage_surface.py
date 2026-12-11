"""Tests for the data-lineage / metadata-asset Generative UI surface."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from surface_karya import (
    LINEAGE_MCP_TOOL,
    AgentHandoffRouter,
    AgentNode,
    HandoffTask,
    LineageSpecError,
    impact_analysis,
    lineage_tool_call,
    render_lineage_mermaid,
    render_lineage_envelope,
    validate_lineage_spec,
    verify_output,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "skills" / "surface-karya-runtime" / "fixtures" / "lineage_graph.json"


def _node(node_id: str, **extra):
    return {"id": node_id, "type": "table", "name": node_id.upper(), "owner": "data-eng", **extra}


def _spec(edges, nodes=("a", "b", "c")):
    return {"nodes": [_node(n) for n in nodes], "edges": [{"source": s, "target": t} for s, t in edges]}


def test_valid_spec_renders_verified_envelope_and_layers():
    spec = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report = validate_lineage_spec(spec)
    assert report.passed and report.issues == () and report.cycle == ()
    assert report.layers[0] == ("snowflake.raw.customers", "snowflake.raw.orders")
    assert report.layers[-1] == ("looker.revenue",)
    envelope = render_lineage_envelope(report, "lineage-revenue", "Revenue dashboard lineage")
    assert envelope["component_type"] == "chart" and envelope["props"]["chart_kind"] == "lineage_dag"
    assert len(envelope["props"]["nodes"]) == 5 and len(envelope["props"]["edges"]) == 4
    assert verify_output(envelope).score == 100


def test_impact_analysis_downstream_and_upstream():
    report = validate_lineage_spec(json.loads(FIXTURE.read_text(encoding="utf-8")))
    assert impact_analysis(report, "snowflake.raw.orders") == ("dbt.stg_orders", "dbt.fct_revenue", "looker.revenue")
    assert set(impact_analysis(report, "looker.revenue", "upstream")) == {
        "dbt.fct_revenue", "dbt.stg_orders", "snowflake.raw.customers", "snowflake.raw.orders"
    }
    assert impact_analysis(report, "looker.revenue") == ()
    with pytest.raises(LineageSpecError, match="Unknown node"):
        impact_analysis(report, "missing")
    with pytest.raises(ValueError, match="direction"):
        impact_analysis(report, "dbt.stg_orders", "sideways")


def test_cycle_is_detected_with_path_and_blocks_rendering():
    report = validate_lineage_spec(_spec([("a", "b"), ("b", "c"), ("c", "a")]))
    assert not report.passed
    assert report.issue_codes == ("cycle",)
    assert report.cycle == ("a", "b", "c", "a")
    assert report.layers == ()
    for render in (render_lineage_mermaid, lambda r: render_lineage_envelope(r, "s", "t"), lambda r: impact_analysis(r, "a")):
        with pytest.raises(LineageSpecError, match="cycle"):
            render(report)


def test_long_chain_cycle_does_not_hit_recursion_limit():
    ids = [f"n{i:03d}" for i in range(200)]
    edges = list(zip(ids, ids[1:])) + [(ids[-1], ids[0])]
    report = validate_lineage_spec(_spec(edges, nodes=ids))
    assert report.issue_codes == ("cycle",) and len(report.cycle) == 201


def test_dangling_self_loop_and_duplicate_edges_are_reported():
    spec = _spec([("a", "b"), ("a", "ghost"), ("b", "b"), ("a", "b"), ("c", "")])
    report = validate_lineage_spec(spec)
    assert not report.passed
    assert report.issue_codes == ("dangling_edge", "duplicate_edge", "invalid_edge", "self_loop")
    assert [(e.source, e.target) for e in report.edges] == [("a", "b")]
    assert "ghost" in next(i.detail for i in report.issues if i.code == "dangling_edge")


def test_node_governance_issues_are_reported_without_guessing():
    spec = {
        "nodes": [
            _node("a"),
            _node("a"),
            {"id": "b", "type": "spreadsheet", "name": "B", "owner": "x"},
            {"id": "c", "type": "view", "name": "C", "owner": "  "},
            _node("d", tags=["pii", ""]),
            {"id": "", "name": "nameless"},
        ],
        "edges": [],
    }
    report = validate_lineage_spec(spec)
    assert report.issue_codes == ("duplicate_node", "invalid_node", "invalid_tags", "missing_owner", "unknown_asset_type")


@pytest.mark.parametrize(
    "spec, code",
    [
        ({"nodes": [_node(f"n{i}") for i in range(201)], "edges": []}, "too_many_nodes"),
        (_spec([("a", "b")] * 501), "too_many_edges"),
        ({"nodes": [], "edges": []}, "spec_shape"),
        ({"nodes": [_node("a")], "edges": "a->b"}, "spec_shape"),
        (["not", "a", "mapping"], "spec_shape"),
    ],
)
def test_oversized_or_malformed_specs_are_rejected_before_traversal(spec, code):
    report = validate_lineage_spec(spec)
    assert not report.passed and report.issue_codes == (code,)
    assert report.nodes == () and report.edges == ()


def test_custom_limits_are_honoured():
    report = validate_lineage_spec(_spec([("a", "b")]), max_nodes=2)
    assert report.issue_codes == ("too_many_nodes",)


def test_mermaid_output_uses_safe_aliases_and_escapes_labels():
    spec = {
        "nodes": [
            {"id": "db.x", "type": "table", "name": 'Evil"]\n<script>', "owner": "o"},
            {"id": "db.y", "type": "dashboard", "name": "Y", "owner": "o"},
        ],
        "edges": [{"source": "db.x", "target": "db.y", "process": 'dbt "run"'}],
    }
    text = render_lineage_mermaid(validate_lineage_spec(spec))
    assert text.startswith("flowchart LR\n")
    assert "<script>" not in text and "db.x" not in text
    assert 'Evil#quot;] #lt;script#gt;' in text
    assert 'n0 -->|"dbt #quot;run#quot;"| n1' in text


def test_mcp_tool_routes_through_handoff_router():
    calls = []

    def caller(name, args):
        calls.append(name)
        return lineage_tool_call(args)

    router = AgentHandoffRouter(agents=(AgentNode("catalog", "Catalog agent"),), tools=(LINEAGE_MCP_TOOL,), mcp_caller=caller)
    ok = router.execute(HandoffTask("l1", "Show lineage", ("catalog",), ((LINEAGE_MCP_TOOL.name, _spec([("a", "b")])),), 1))
    assert ok.status == "COMPLETED" and calls == ["render_lineage_surface"]

    missing = router.execute(HandoffTask("l2", "Show lineage", ("catalog",), ((LINEAGE_MCP_TOOL.name, {"nodes": [_node("a")]}),), 1))
    assert missing.status == "BLOCKED_SCHEMA"

    result = lineage_tool_call(_spec([("a", "b")]))
    assert result["ok"] and result["ui_score"] == 100 and result["mermaid"].startswith("flowchart LR")
    bad = lineage_tool_call(_spec([("a", "zzz")]))
    assert bad["ok"] is False and bad["issues"][0]["code"] == "dangling_edge"


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "surface_karya.cli", "lineage-check", *args],
        cwd=str(REPO_ROOT), capture_output=True, text=True, check=False,
    )


def test_cli_lineage_check(tmp_path: Path):
    res = _run_cli(str(FIXTURE), "--impact", "dbt.stg_orders", "--mermaid")
    assert res.returncode == 0
    out = json.loads(res.stdout)
    assert out["ui_score"] == 100 and out["downstream_impact"] == ["dbt.fct_revenue", "looker.revenue"]
    assert out["mermaid"].startswith("flowchart LR")

    cyclic = tmp_path / "cyclic.json"
    cyclic.write_text(json.dumps(_spec([("a", "b"), ("b", "a")])), encoding="utf-8")
    bad = _run_cli(str(cyclic))
    assert bad.returncode == 1 and json.loads(bad.stdout)["issues"][0]["code"] == "cycle"

    unknown = _run_cli(str(FIXTURE), "--impact", "nope")
    assert unknown.returncode == 2 and "Unknown node" in unknown.stderr
