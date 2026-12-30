"""Tests for service-agent reply verification and feedback loop gate."""

from __future__ import annotations

import pytest

from surface_karya.agent_response_feedback import (
    AgentDraftResponse,
    FeedbackConfigError,
    FeedbackLoopLedger,
    FeedbackPolicy,
    ReviewAction,
    evaluate_agent_response,
    run_agent_response_eval,
)


def _draft(**over) -> AgentDraftResponse:
    base = {
        "ticket_id": "t-100",
        "agent_id": "svc-agent-1",
        "text": "Your order ships tomorrow per kb://shipping-v2.",
        "confidence": 0.92,
        "latency_ms": 180.0,
        "citations": ("kb://shipping-v2",),
    }
    base.update(over)
    return AgentDraftResponse(**base)


def test_normal_verified_reply_auto_sends() -> None:
    policy = FeedbackPolicy(allowed_sources=("kb://shipping-v2",))
    res = evaluate_agent_response(_draft(), policy)
    assert res.action is ReviewAction.AUTO_SEND
    assert res.reasons == ()
    assert res.redacted_text == _draft().text


def test_empty_and_malformed_inputs_rejected() -> None:
    with pytest.raises(FeedbackConfigError, match="non-empty"):
        _draft(ticket_id="   ")
    with pytest.raises(FeedbackConfigError, match="confidence"):
        _draft(confidence=1.4)
    with pytest.raises(FeedbackConfigError, match="latency_ms"):
        _draft(latency_ms=float("nan"))
    with pytest.raises(FeedbackConfigError, match="min_confidence"):
        FeedbackPolicy(min_confidence=-0.1)


def test_empty_reply_text_escalates_with_remediation() -> None:
    res = evaluate_agent_response(_draft(text="   "), FeedbackPolicy(allowed_sources=("kb://shipping-v2",)))
    assert res.action is ReviewAction.BLOCK_POLICY
    assert "empty_reply" in res.reasons and res.remediation


def test_boundary_confidence_and_latency_sla() -> None:
    policy = FeedbackPolicy(allowed_sources=("kb://shipping-v2",), min_confidence=0.80, max_latency_ms=500.0)
    at_bound = evaluate_agent_response(_draft(confidence=0.80, latency_ms=500.0), policy)
    assert at_bound.action is ReviewAction.AUTO_SEND
    below = evaluate_agent_response(_draft(confidence=0.799), policy)
    assert below.action is ReviewAction.ESCALATE_SUPERVISOR
    slow = evaluate_agent_response(_draft(latency_ms=500.1), policy)
    assert slow.action is ReviewAction.ESCALATE_SUPERVISOR and "latency_sla_exceeded" in slow.reasons


def test_secret_leak_uncited_claim_and_policy_hook_failure() -> None:
    policy = FeedbackPolicy(allowed_sources=("kb://shipping-v2",), blocked_phrases=("guaranteed refund",))
    leaked = evaluate_agent_response(_draft(text="Use token sk-secretvalue123456 per kb://shipping-v2"), policy)
    assert leaked.action is ReviewAction.REDACT_AND_RETRY
    assert "sk-secretvalue123456" not in leaked.redacted_text and "[REDACTED]" in leaked.redacted_text
    bad_cite = evaluate_agent_response(_draft(citations=("kb://fake",)), policy)
    assert bad_cite.action is ReviewAction.ESCALATE_SUPERVISOR and "invalid_citation" in bad_cite.reasons
    def broken_checker(_d: AgentDraftResponse) -> bool:
        raise TimeoutError("policy backend timed out")
    failed = evaluate_agent_response(_draft(), policy, policy_checker=broken_checker)
    assert failed.action is ReviewAction.FALLBACK_UNAVAILABLE and "TimeoutError" in failed.remediation


def test_property_conservation_and_feedback_ledger_trend() -> None:
    ledger = FeedbackLoopLedger()
    ledger.record("t-1", approved=False, category="invalid_citation")
    ledger.record("t-2", approved=True, category="ok")
    ledger.record("t-3", approved=True, category="ok")
    snap = ledger.summary()
    assert snap["total"] == 3 and snap["approved"] == 2 and snap["rejected"] == 1
    assert snap["by_category"]["invalid_citation"] == 1
    summary = run_agent_response_eval()
    assert (summary["cases_total"], summary["gated_handled"], summary["conservation_ok"]) == (12, 12, True)
    assert summary["baseline_handled"] < summary["gated_handled"]
