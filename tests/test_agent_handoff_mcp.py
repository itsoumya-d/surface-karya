"""Unit tests for MCP tool-contract and multi-agent handoff router."""

import pytest

from surface_karya import (
    AgentHandoffError,
    AgentHandoffRouter,
    AgentNode,
    HandoffTask,
    McpToolDescriptor,
    run_handoff_eval_benchmark,
)


def _router(mcp_caller=None) -> AgentHandoffRouter:
    return AgentHandoffRouter(
        agents=(
            AgentNode("planner", "Planner", ("mcp:read",)),
            AgentNode("responder", "Responder", ("mcp:read",)),
            AgentNode("executor", "Executor", ("mcp:read", "mcp:write")),
        ),
        tools=(
            McpToolDescriptor("fetch_ticket", ("id",), "mcp:read"),
            McpToolDescriptor("dispatch_action", ("target",), "mcp:write"),
        ),
        mcp_caller=mcp_caller,
    )


def test_normal_multi_agent_mcp_handoff_and_ui_verification():
    router = _router()
    res = router.execute(HandoffTask("t-ok", "Resolve billing alert", ("planner", "executor"), (("fetch_ticket", {"id": "TK-1"}), ("dispatch_action", {"target": "crm"})), max_hops=2))
    assert res.status == "COMPLETED"
    assert res.ui_passed is True
    assert res.ui_score == 100
    assert len(res.handoff_digest) == 64
    assert len(res.trace) == 4


def test_empty_inputs_raise_value_error():
    with pytest.raises(ValueError, match="At least one AgentNode"):
        AgentHandoffRouter(agents=())
    router = _router()
    with pytest.raises(ValueError, match="non-empty"):
        router.execute(HandoffTask("  ", "Goal", ("planner",)))
    with pytest.raises(ValueError, match="route"):
        router.execute(HandoffTask("t-1", "Goal", ()))


def test_malformed_inputs_and_unauthorized_scope_or_schema_blocked():
    router = _router()
    with pytest.raises(ValueError, match="max_hops"):
        router.execute(HandoffTask("t-2", "Goal", ("planner",), max_hops=0))
    with pytest.raises(ValueError, match="Unknown agent_id"):
        router.execute(HandoffTask("t-3", "Goal", ("ghost",)))

    bad_scope = router.execute(HandoffTask("t-4", "Write CRM", ("planner",), (("dispatch_action", {"target": "crm"}),)))
    assert bad_scope.status == "BLOCKED_SCOPE"
    bad_schema = router.execute(HandoffTask("t-5", "Write CRM", ("executor",), (("dispatch_action", {}),)))
    assert bad_schema.status == "BLOCKED_SCHEMA"


def test_boundary_max_hops_exact_limit_and_cycle_detection():
    router = _router()
    exact = router.execute(HandoffTask("t-bnd-ok", "Boundary pass", ("planner", "executor"), max_hops=2))
    assert exact.status == "COMPLETED"
    assert exact.hops_used == 2

    exceeded = router.execute(HandoffTask("t-bnd-fail", "Over hops", ("planner", "responder", "executor"), max_hops=2))
    assert exceeded.status == "BLOCKED_HOP_OR_CYCLE"

    cycle = router.execute(HandoffTask("t-cyc", "Loop", ("planner", "responder", "planner"), max_hops=5))
    assert cycle.status == "BLOCKED_HOP_OR_CYCLE"


def test_external_mcp_tool_timeout_or_malformed_response_raises_clear_error():
    def timeout_caller(name, _args):
        raise TimeoutError(f"{name} timed out after 5s")

    with pytest.raises(AgentHandoffError, match="timed out"):
        _router(timeout_caller).execute(HandoffTask("t-ext", "Call MCP", ("planner",), (("fetch_ticket", {"id": "9"}),)))
    with pytest.raises(AgentHandoffError, match="non-dict"):
        _router(lambda _n, _a: "not-a-dict").execute(HandoffTask("t-bad", "Call MCP", ("planner",), (("fetch_ticket", {"id": "9"}),)))


def test_deterministic_digest_and_12_case_eval_benchmark():
    r1 = _router().execute(HandoffTask("t-inv", "Same task", ("planner", "responder")))
    r2 = _router().execute(HandoffTask("t-inv", "Same task", ("planner", "responder")))
    assert r1.handoff_digest == r2.handoff_digest
    summary = run_handoff_eval_benchmark()
    assert summary.total_cases == 12
    assert summary.baseline_passed == 5
    assert summary.router_passed == 12
    assert summary.router_accuracy == 1.0
