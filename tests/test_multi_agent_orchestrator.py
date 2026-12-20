"""Tests for surface_karya.multi_agent_orchestrator."""

from __future__ import annotations

import pytest

from surface_karya.multi_agent_orchestrator import (
    AgentStep,
    MultiAgentOrchestrator,
    OrchestratorError,
    OrchestratorPolicy,
    run_multi_agent_eval,
)


def _make_orch(max_steps: int = 4, max_chars: int = 200) -> MultiAgentOrchestrator:
    def runner(agent: str, tool: str, payload: str) -> str:
        if agent == "down":
            raise TimeoutError("agent timeout")
        if agent == "blank":
            return "   "
        return f"{agent}:{tool}:{payload}"

    policy = OrchestratorPolicy(
        allowed_tools=frozenset({"retrieve", "summarize", "verify"}),
        max_steps=max_steps,
        max_payload_chars=max_chars,
    )
    return MultiAgentOrchestrator(policy, runner)


def test_normal_workflow_checkpoints_and_redacts_pii() -> None:
    orch = _make_orch()
    steps = (
        AgentStep("s1", "planner", "retrieve", "Contact alice@example.com for docs"),
        AgentStep("s2", "writer", "summarize", "Summarize case"),
    )
    res = orch.run("wf-ok", steps)
    assert res.status == "completed"
    assert len(res.records) == 2
    assert "alice@example.com" not in res.records[0].output
    assert "[REDACTED_EMAIL]" in res.records[0].output
    assert res.final_digest == res.records[-1].checkpoint_hash
    assert len(res.final_digest) == 16


def test_empty_input_rejected() -> None:
    orch = _make_orch()
    with pytest.raises(OrchestratorError) as e1:
        orch.run("  ", (AgentStep("s1", "planner", "retrieve", "x"),))
    assert e1.value.code == "EMPTY_INPUT"
    with pytest.raises(OrchestratorError) as e2:
        orch.run("wf-empty", ())
    assert e2.value.code == "EMPTY_INPUT"


def test_malformed_input_and_duplicate_steps_rejected() -> None:
    orch = _make_orch()
    with pytest.raises(OrchestratorError) as e1:
        orch.run(
            "wf-dup",
            (
                AgentStep("s1", "planner", "retrieve", "a"),
                AgentStep("s1", "writer", "summarize", "b"),
            ),
        )
    assert e1.value.code == "MALFORMED_INPUT"
    blocked = orch.run("wf-block", (AgentStep("s1", "planner", "shell_exec", "rm"),))
    assert blocked.status == "blocked"
    assert blocked.blocked_reasons == ("DISALLOWED_TOOL:s1:shell_exec",)


def test_boundary_step_budget_and_payload_length() -> None:
    orch = _make_orch(max_steps=2, max_chars=10)
    ok = orch.run(
        "wf-b",
        (
            AgentStep("s1", "a", "retrieve", "1234567890"),
            AgentStep("s2", "a", "summarize", "ok"),
        ),
    )
    assert ok.status == "completed"
    with pytest.raises(OrchestratorError) as e_steps:
        orch.run(
            "wf-over",
            (
                AgentStep("s1", "a", "retrieve", "1"),
                AgentStep("s2", "a", "retrieve", "2"),
                AgentStep("s3", "a", "retrieve", "3"),
            ),
        )
    assert e_steps.value.code == "STEP_BUDGET_EXCEEDED"
    with pytest.raises(OrchestratorError) as e_chars:
        orch.run("wf-long", (AgentStep("s1", "a", "retrieve", "12345678901"),))
    assert e_chars.value.code == "MALFORMED_INPUT"


def test_dependency_fallback_and_total_failure() -> None:
    orch = _make_orch()
    recovered = orch.run(
        "wf-fb",
        (AgentStep("s1", "down", "retrieve", "doc", fallback_agents=("blank", "backup")),),
    )
    assert recovered.status == "completed"
    assert recovered.records[0].executed_by == "backup"
    assert recovered.records[0].used_fallback is True

    with pytest.raises(OrchestratorError) as exc:
        orch.run("wf-fail", (AgentStep("s1", "down", "retrieve", "doc", fallback_agents=("blank",)),))
    assert exc.value.code == "ALL_AGENTS_FAILED"


def test_property_deterministic_digest_and_eval_suite() -> None:
    orch = _make_orch()
    steps = (AgentStep("s1", "a", "retrieve", "case"), AgentStep("s2", "b", "verify", "check"))
    assert orch.run("wf-p", steps).final_digest == orch.run("wf-p", steps).final_digest
    summary = run_multi_agent_eval()
    assert summary["total_cases"] == 12
    assert summary["orchestrator_passed"] == 12
    assert summary["naive_baseline_passed"] == 3
