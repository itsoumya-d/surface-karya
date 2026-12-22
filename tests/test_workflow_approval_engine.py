"""Tests for internal agent workflow state, context, and approval engine."""

from __future__ import annotations

import pytest

from surface_karya.workflow_approval_engine import (
    ApprovalEvalSummary,
    ContextDoc,
    WorkflowConfigError,
    WorkflowPlan,
    WorkflowPolicy,
    WorkflowRunOutcome,
    execute_workflow_step,
    run_workflow_approval_eval,
)


def _policy(**overrides: object) -> WorkflowPolicy:
    base = dict(
        allowed_tools=("kb_lookup", "ticket_summary", "payout_execute"),
        approval_required_tools=("payout_execute",),
        max_context_chars=240,
        required_output_keys=("summary", "citations"),
        min_citations=1,
    )
    base.update(overrides)
    return WorkflowPolicy(**base)


def _plan(**overrides: object) -> WorkflowPlan:
    base = dict(
        run_id="run-1",
        tool="kb_lookup",
        docs=(ContextDoc("kb-1", "Verified withdrawal policy document."),),
        require_human_approval=False,
        human_approved=False,
    )
    base.update(overrides)
    return WorkflowPlan(**base)


def test_normal_workflow_executes_and_validates_structured_output() -> None:
    out = execute_workflow_step(
        _plan(),
        _policy(),
        lambda tool, ctx: {"summary": f"ok:{tool}:{len(ctx)}", "citations": ["kb-1"]},
    )
    assert isinstance(out, WorkflowRunOutcome)
    assert out.state == "completed"
    assert out.approved_output == {"summary": "ok:kb_lookup:36", "citations": ["kb-1"]}
    assert out.error_code is None
    assert len(out.audit_digest) == 64


def test_empty_inputs_rejected() -> None:
    with pytest.raises(WorkflowConfigError, match="run_id"):
        execute_workflow_step(_plan(run_id="  "), _policy(), lambda *_: {})
    with pytest.raises(WorkflowConfigError, match="tool"):
        execute_workflow_step(_plan(tool=""), _policy(), lambda *_: {})
    with pytest.raises(WorkflowConfigError, match="allowed_tools"):
        execute_workflow_step(_plan(), _policy(allowed_tools=()), lambda *_: {})
    with pytest.raises(WorkflowConfigError, match="cases"):
        run_workflow_approval_eval([])


def test_malformed_inputs_and_output_schema_rejected() -> None:
    with pytest.raises(WorkflowConfigError, match="max_context_chars"):
        execute_workflow_step(_plan(), _policy(max_context_chars=0), lambda *_: {})
    bad_schema = execute_workflow_step(_plan(), _policy(), lambda *_: {"summary": "missing citations"})
    assert bad_schema.state == "failed"
    assert bad_schema.error_code == "missing_output_keys"
    bad_cite = execute_workflow_step(
        _plan(), _policy(), lambda *_: {"summary": "invented", "citations": ["kb-unknown"]}
    )
    assert bad_cite.state == "failed"
    assert bad_cite.error_code == "ungrounded_citation"


def test_boundary_context_budget_and_approval_gate() -> None:
    exact_doc = ContextDoc("kb-1", "x" * 240)
    ok = execute_workflow_step(
        _plan(docs=(exact_doc,)), _policy(max_context_chars=240), lambda *_: {"summary": "ok", "citations": ["kb-1"]}
    )
    assert ok.state == "completed"
    assert ok.context_chars == 240

    over_doc = ContextDoc("kb-1", "x" * 241)
    over = execute_workflow_step(
        _plan(docs=(over_doc,)), _policy(max_context_chars=240), lambda *_: {"summary": "ok", "citations": ["kb-1"]}
    )
    assert over.state == "escalated"
    assert over.error_code == "context_budget_exceeded"

    pending = execute_workflow_step(
        _plan(tool="payout_execute", human_approved=False),
        _policy(),
        lambda *_: {"summary": "should-not-run", "citations": ["kb-1"]},
    )
    assert pending.state == "awaiting_approval"
    assert pending.error_code == "human_approval_required"

    approved = execute_workflow_step(
        _plan(tool="payout_execute", human_approved=True),
        _policy(),
        lambda *_: {"summary": "sent", "citations": ["kb-1"]},
    )
    assert approved.state == "completed"


def test_dependency_tool_failure_handled_and_secret_redacted() -> None:
    def boom(_: str, __: str) -> dict[str, object]:
        raise RuntimeError("rpc timeout token=super-secret-xyz api_key=abc123")

    out = execute_workflow_step(_plan(), _policy(), boom)
    assert out.state == "failed"
    assert out.error_code == "tool_error"
    assert "super-secret-xyz" not in (out.error_detail or "")
    assert "abc123" not in (out.error_detail or "")


def test_invariants_digest_determinism_and_allowlist() -> None:
    runner = lambda *_: {"summary": "ok", "citations": ["kb-1"]}
    r1 = execute_workflow_step(_plan(), _policy(), runner)
    r2 = execute_workflow_step(_plan(), _policy(), runner)
    assert r1 == r2
    assert r1.state in {"completed", "awaiting_approval", "escalated", "failed"}
    blocked = execute_workflow_step(_plan(tool="shell_exec"), _policy(), runner)
    assert blocked.state == "failed"
    assert blocked.error_code == "unapproved_tool"


def test_eval_suite_beats_naive_baseline() -> None:
    summary = run_workflow_approval_eval()
    assert isinstance(summary, ApprovalEvalSummary)
    assert summary.total_cases == 12
    assert summary.after_correct == 12
    assert summary.after_correct > summary.before_correct
    assert summary.after_accuracy == 1.0
    assert summary.elapsed_ms >= 0.0
