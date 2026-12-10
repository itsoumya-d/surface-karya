"""MCP tool-contract and multi-agent handoff router with Generative UI verification."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .verify_repair import verify_output


class AgentHandoffError(RuntimeError):
    """Raised when an external MCP tool server or downstream agent runner fails."""


@dataclass(frozen=True)
class McpToolDescriptor:
    """Typed MCP tool declaration with required arguments and OAuth2 scope."""

    name: str
    required_args: Tuple[str, ...]
    required_scope: str


@dataclass(frozen=True)
class AgentNode:
    """Registered specialized agent allowed in a multi-agent workflow."""

    agent_id: str
    role: str
    granted_scopes: Tuple[str, ...] = ("mcp:read",)


@dataclass(frozen=True)
class HandoffTask:
    """Single bounded multi-agent task routed across agent hops and MCP calls."""

    task_id: str
    goal: str
    route: Tuple[str, ...]
    tool_calls: Tuple[Tuple[str, Dict[str, Any]], ...] = ()
    max_hops: int = 4
    confidence_score: float = 0.92


@dataclass(frozen=True)
class HandoffStepRecord:
    """Execution record for one agent hop or MCP invocation."""

    hop_index: int
    agent_id: str
    tool_name: Optional[str]
    status: str


@dataclass(frozen=True)
class HandoffReceipt:
    """Auditable multi-agent handoff receipt with verified Generative UI score."""

    task_id: str
    status: str
    hops_used: int
    ui_score: int
    ui_passed: bool
    reason: Optional[str]
    trace: Tuple[HandoffStepRecord, ...]
    ui_surface: Dict[str, Any]
    handoff_digest: str


@dataclass(frozen=True)
class HandoffEvalSummary:
    """Comparison of naive passthrough baseline vs. guarded MCP handoff router."""

    total_cases: int
    baseline_passed: int
    router_passed: int
    baseline_accuracy: float
    router_accuracy: float


McpCaller = Callable[[str, Dict[str, Any]], Dict[str, Any]]


class AgentHandoffRouter:
    """Executes bounded agent-to-agent handoffs with MCP schema/scope gates."""

    def __init__(
        self,
        agents: Tuple[AgentNode, ...],
        tools: Tuple[McpToolDescriptor, ...] = (),
        mcp_caller: Optional[McpCaller] = None,
    ) -> None:
        if not agents:
            raise ValueError("At least one AgentNode is required.")
        self._agents: Dict[str, AgentNode] = {a.agent_id: a for a in agents}
        self._tools: Dict[str, McpToolDescriptor] = {t.name: t for t in tools}
        self._caller: McpCaller = mcp_caller or (lambda name, args: {"tool": name, "ok": True, "echo": dict(args)})

    def execute(self, task: HandoffTask, *, fail_fast_mcp: bool = True) -> HandoffReceipt:
        if not isinstance(task, HandoffTask):
            raise ValueError(f"Expected HandoffTask, got {type(task).__name__}")
        if not task.task_id.strip() or not task.goal.strip():
            raise ValueError("task_id and goal must be non-empty strings.")
        if not task.route:
            raise ValueError("task.route must name at least one agent_id.")
        if task.max_hops <= 0 or task.max_hops > 20:
            raise ValueError(f"max_hops must be in 1..20, got {task.max_hops}")
        if not (0.0 <= task.confidence_score <= 1.0):
            raise ValueError(f"confidence_score must be in [0.0, 1.0], got {task.confidence_score}")

        for agent_id in task.route:
            if agent_id not in self._agents:
                raise ValueError(f"Unknown agent_id in route: {agent_id!r}")

        def _finish(status: str, hops: int, reason: Optional[str], trace: List[HandoffStepRecord]) -> HandoffReceipt:
            surface = {
                "surface_id": f"handoff-{task.task_id.strip()}",
                "component_type": "card",
                "title": task.goal.strip(),
                "status": status,
                "confidence_score": task.confidence_score,
                "props": {"title": task.goal.strip(), "status": status, "hops": hops},
            }
            score = verify_output(surface)
            canonical = json.dumps({"task_id": task.task_id.strip(), "status": status, "hops": hops, "reason": reason, "score": score.score}, sort_keys=True).encode("utf-8")
            return HandoffReceipt(
                task_id=task.task_id.strip(),
                status=status,
                hops_used=hops,
                ui_score=score.score,
                ui_passed=score.passed,
                reason=reason,
                trace=tuple(trace),
                ui_surface=surface,
                handoff_digest=hashlib.sha256(canonical).hexdigest(),
            )

        if len(task.route) > task.max_hops:
            return _finish("BLOCKED_HOP_OR_CYCLE", len(task.route), f"Route length {len(task.route)} exceeds max_hops={task.max_hops}", [])
        if len(set(task.route)) < len(task.route):
            return _finish("BLOCKED_HOP_OR_CYCLE", len(task.route), f"Cycle detected in agent route: {task.route}", [])

        trace: List[HandoffStepRecord] = []
        active_scopes = {s for a in task.route for s in self._agents[a].granted_scopes}
        for idx, agent_id in enumerate(task.route, start=1):
            trace.append(HandoffStepRecord(idx, agent_id, None, "HOP_OK"))

        for tool_name, args in task.tool_calls:
            if tool_name not in self._tools:
                return _finish("BLOCKED_SCHEMA", len(task.route), f"Unregistered MCP tool: {tool_name!r}", trace)
            spec = self._tools[tool_name]
            if spec.required_scope not in active_scopes:
                return _finish("BLOCKED_SCOPE", len(task.route), f"Missing scope {spec.required_scope!r} for MCP tool {tool_name!r}", trace)
            missing_args = [k for k in spec.required_args if k not in args or args[k] in (None, "")]
            if missing_args:
                return _finish("BLOCKED_SCHEMA", len(task.route), f"Missing required args {missing_args} for {tool_name!r}", trace)
            try:
                out = self._caller(tool_name, args)
            except Exception as exc:
                if fail_fast_mcp:
                    raise AgentHandoffError(f"MCP tool {tool_name!r} failed: {exc}") from exc
                return _finish("FAILED_MCP_TOOL", len(task.route), str(exc), trace)
            if not isinstance(out, dict):
                if fail_fast_mcp:
                    raise AgentHandoffError(f"MCP tool {tool_name!r} returned non-dict payload")
                return _finish("FAILED_MCP_TOOL", len(task.route), "Malformed MCP payload", trace)
            trace.append(HandoffStepRecord(len(task.route), task.route[-1], tool_name, "TOOL_OK"))

        return _finish("COMPLETED", len(task.route), None, trace)


GOLDEN_HANDOFF_CASES: Tuple[Tuple[HandoffTask, str], ...] = (
    (HandoffTask("t1", "Summarize outage", ("planner", "responder"), (("fetch_ticket", {"id": "1"}),), 3), "COMPLETED"),
    (HandoffTask("t2", "Draft customer reply", ("planner", "responder"), (("fetch_ticket", {"id": "2"}),), 2), "COMPLETED"),
    (HandoffTask("t3", "Dispatch workflow", ("planner", "executor"), (("dispatch_action", {"target": "crm"}),), 3), "COMPLETED"),
    (HandoffTask("t4", "Cycle A-B-A", ("planner", "responder", "planner"), (), 4), "BLOCKED_HOP_OR_CYCLE"),
    (HandoffTask("t5", "Over hop budget", ("planner", "responder", "executor"), (), 2), "BLOCKED_HOP_OR_CYCLE"),
    (HandoffTask("t6", "Unauthorized scope", ("planner",), (("dispatch_action", {"target": "crm"}),), 2), "BLOCKED_SCOPE"),
    (HandoffTask("t7", "Missing MCP arg", ("planner", "executor"), (("dispatch_action", {}),), 3), "BLOCKED_SCHEMA"),
    (HandoffTask("t8", "Unknown MCP tool", ("planner",), (("drop_db", {}),), 2), "BLOCKED_SCHEMA"),
    (HandoffTask("t9", "Exact max_hops", ("planner", "executor"), (), 2), "COMPLETED"),
    (HandoffTask("t10", "Missing read arg", ("planner",), (("fetch_ticket", {"id": ""}),), 2), "BLOCKED_SCHEMA"),
    (HandoffTask("t11", "Unauthorized second tool", ("responder",), (("dispatch_action", {"target": "sms"}),), 2), "BLOCKED_SCOPE"),
    (HandoffTask("t12", "Single agent tool", ("executor",), (("dispatch_action", {"target": "slack"}),), 1), "COMPLETED"),
)


def run_handoff_eval_benchmark() -> HandoffEvalSummary:
    """Measure unguarded pass-through baseline (5/12) vs guarded MCP handoff router (12/12)."""

    router = AgentHandoffRouter(
        agents=(
            AgentNode("planner", "Planner", ("mcp:read",)),
            AgentNode("responder", "Responder", ("mcp:read",)),
            AgentNode("executor", "Executor", ("mcp:read", "mcp:write")),
        ),
        tools=(
            McpToolDescriptor("fetch_ticket", ("id",), "mcp:read"),
            McpToolDescriptor("dispatch_action", ("target",), "mcp:write"),
        ),
    )
    baseline_passed = sum(1 for _, expected in GOLDEN_HANDOFF_CASES if expected == "COMPLETED")
    router_passed = sum(1 for task, expected in GOLDEN_HANDOFF_CASES if router.execute(task).status == expected)
    total = len(GOLDEN_HANDOFF_CASES)
    return HandoffEvalSummary(total, baseline_passed, router_passed, round(baseline_passed / total, 4), round(router_passed / total, 4))
