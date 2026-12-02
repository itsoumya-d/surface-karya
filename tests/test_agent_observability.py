"""Tests for grounded retrieval pipelines, citation auditing, and evaluation observability."""

from __future__ import annotations

import pytest

from surface_karya import (
    AgentEvaluationHarness,
    AgentExecutionOutput,
    AgentObservabilityError,
    AgentTraceCase,
    RetrievalChunk,
)


def _sample_retriever(query: str) -> list[RetrievalChunk]:
    return [
        RetrievalChunk("doc-sla", f"Policy on {query}", 0.91),
        RetrievalChunk("doc-old", "Unrelated archive chunk", 0.30),
    ]


def _grounded_runner(case: AgentTraceCase, chunks: list[RetrievalChunk]) -> AgentExecutionOutput:
    return AgentExecutionOutput(
        cited_doc_ids=[c.doc_id for c in chunks],
        answer="Verified SLA posture from retrieved policy.",
        latency_ms=145.0,
        tokens_used=320,
    )


def test_evaluate_grounded_run_passes_and_emits_audit_digest() -> None:
    harness = AgentEvaluationHarness(_sample_retriever, _grounded_runner, min_retrieval_score=0.5)
    report = harness.evaluate([AgentTraceCase("c1", "SLA policy", ["doc-sla"])])
    assert report.passed is True
    assert report.passed_cases == 1
    assert len(report.audit_digest) == 64


def test_empty_cases_raises_observability_error() -> None:
    harness = AgentEvaluationHarness(_sample_retriever, _grounded_runner)
    with pytest.raises(AgentObservabilityError, match="at least one"):
        harness.evaluate([])


def test_malformed_trace_empty_query_raises_error() -> None:
    harness = AgentEvaluationHarness(_sample_retriever, _grounded_runner)
    with pytest.raises(AgentObservabilityError, match="query must be non-empty"):
        harness.evaluate([AgentTraceCase("c-bad", "   ", ["doc-sla"])])


def test_boundary_retrieval_score_exact_threshold_passes() -> None:
    harness = AgentEvaluationHarness(
        lambda _q: [RetrievalChunk("doc-edge", "Boundary match", 0.5)],
        _grounded_runner,
        min_retrieval_score=0.5,
    )
    report = harness.evaluate([AgentTraceCase("c-edge", "boundary", ["doc-edge"])])
    assert report.passed is True
    assert report.cases[0].retrieval_recall == 1.0


def test_retriever_timeout_failure_raises_clear_error() -> None:
    def _failing_retriever(_query: str) -> list[RetrievalChunk]:
        raise TimeoutError("vector index read timed out")

    harness = AgentEvaluationHarness(_failing_retriever, _grounded_runner)
    with pytest.raises(AgentObservabilityError, match="Retriever failed.*timed out"):
        harness.evaluate([AgentTraceCase("c-timeout", "failover", ["doc-sla"])])


def test_unverified_citation_fails_grounding_and_blocks_pass() -> None:
    def _hallucinating_runner(_c: AgentTraceCase, _chunks: list[RetrievalChunk]) -> AgentExecutionOutput:
        return AgentExecutionOutput(["doc-invented"], "Claim without evidence.", 90.0, 120)

    harness = AgentEvaluationHarness(_sample_retriever, _hallucinating_runner)
    report = harness.evaluate([AgentTraceCase("c-hallucinate", "SLA policy", ["doc-sla"])])
    assert report.passed is False
    assert report.cases[0].grounded_citations_ok is False
    assert any("ungrounded citations" in reason for reason in report.cases[0].failure_reasons)


def test_audit_digest_invariant_is_deterministic_across_replays() -> None:
    harness = AgentEvaluationHarness(_sample_retriever, _grounded_runner)
    cases = [AgentTraceCase("c1", "SLA policy", ["doc-sla"]), AgentTraceCase("c2", "runbook", ["doc-sla"])]
    first = harness.evaluate(cases)
    second = harness.evaluate(cases)
    assert first.audit_digest == second.audit_digest
