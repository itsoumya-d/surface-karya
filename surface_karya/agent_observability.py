"""Grounded retrieval pipeline, orchestration evaluation harness, and audit observability."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from typing import Callable, Dict, List, Optional, Sequence


class AgentObservabilityError(ValueError):
    """Raised when retrieval pipelines, run traces, or evaluation thresholds are invalid."""


@dataclass(frozen=True)
class RetrievalChunk:
    """Single document chunk returned by a customer retrieval store."""

    doc_id: str
    content: str
    score: float


@dataclass(frozen=True)
class AgentTraceCase:
    """Single orchestration and retrieval test case executed through an agent harness."""

    case_id: str
    query: str
    expected_doc_ids: List[str]
    max_latency_ms: float = 2000.0
    max_tokens: int = 4096


@dataclass(frozen=True)
class AgentExecutionOutput:
    """Observed output returned by an agent executor against retrieved context."""

    cited_doc_ids: List[str]
    answer: str
    latency_ms: float
    tokens_used: int


@dataclass(frozen=True)
class CaseEvaluationResult:
    """Per-case audit record verifying retrieval recall, grounding, latency, and token budgets."""

    case_id: str
    passed: bool
    retrieval_recall: float
    grounded_citations_ok: bool
    within_budget: bool
    latency_ms: float
    failure_reasons: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class EvaluationReport:
    """Aggregate evaluation harness verdict with deterministic SHA-256 audit digest."""

    total_cases: int
    passed_cases: int
    pass_rate: float
    p95_latency_ms: float
    passed: bool
    audit_digest: str
    cases: List[CaseEvaluationResult]


RetrieverFn = Callable[[str], Sequence[RetrievalChunk]]
AgentRunnerFn = Callable[[AgentTraceCase, Sequence[RetrievalChunk]], AgentExecutionOutput]


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[rank], 2)


class AgentEvaluationHarness:
    """Evaluates retrieval pipelines and multi-step agent runs with audit-ready traces."""

    def __init__(
        self,
        retriever: RetrieverFn,
        runner: AgentRunnerFn,
        min_retrieval_score: float = 0.5,
        min_pass_rate: float = 1.0,
    ) -> None:
        if not callable(retriever):
            raise AgentObservabilityError("retriever must be callable")
        if not callable(runner):
            raise AgentObservabilityError("runner must be callable")
        if not (0.0 <= min_retrieval_score <= 1.0):
            raise AgentObservabilityError("min_retrieval_score must be in [0.0, 1.0]")
        if not (0.0 <= min_pass_rate <= 1.0):
            raise AgentObservabilityError("min_pass_rate must be in [0.0, 1.0]")
        self.retriever = retriever
        self.runner = runner
        self.min_retrieval_score = min_retrieval_score
        self.min_pass_rate = min_pass_rate

    def evaluate(self, cases: Sequence[AgentTraceCase]) -> EvaluationReport:
        """Execute all cases against live/injected retrieval and produce signed audit report."""
        if not cases:
            raise AgentObservabilityError("cases must contain at least one AgentTraceCase")

        results: List[CaseEvaluationResult] = []
        latencies: List[float] = []

        for case in cases:
            if not case.case_id or not case.case_id.strip():
                raise AgentObservabilityError("case_id must be non-empty")
            if not case.query or not case.query.strip():
                raise AgentObservabilityError(f"case '{case.case_id}' query must be non-empty")
            if case.max_latency_ms <= 0 or case.max_tokens <= 0:
                raise AgentObservabilityError(f"case '{case.case_id}' budgets must be positive")

            try:
                raw_chunks = list(self.retriever(case.query))
            except Exception as exc:
                raise AgentObservabilityError(f"Retriever failed on case '{case.case_id}': {exc}") from exc

            qualified = [c for c in raw_chunks if c.score >= self.min_retrieval_score]
            retrieved_ids = {c.doc_id for c in qualified}

            try:
                output = self.runner(case, qualified)
            except Exception as exc:
                raise AgentObservabilityError(f"Agent runner failed on case '{case.case_id}': {exc}") from exc

            if output.latency_ms < 0 or output.tokens_used < 0:
                raise AgentObservabilityError(f"case '{case.case_id}' emitted negative latency or tokens")

            latencies.append(output.latency_ms)
            failures: List[str] = []

            expected = set(case.expected_doc_ids)
            recall = round(len(expected & retrieved_ids) / len(expected), 4) if expected else 1.0
            if expected and not expected.issubset(retrieved_ids):
                failures.append(f"missing expected retrieved docs: {sorted(expected - retrieved_ids)}")

            cited = set(output.cited_doc_ids)
            ungrounded = sorted(cited - retrieved_ids)
            grounded_ok = bool(output.answer.strip()) and not ungrounded and (not expected or bool(cited))
            if not output.answer.strip():
                failures.append("empty agent answer")
            if ungrounded:
                failures.append(f"ungrounded citations not in retrieved context: {ungrounded}")
            if expected and not cited:
                failures.append("missing citations for grounded query")

            budget_ok = output.latency_ms <= case.max_latency_ms and output.tokens_used <= case.max_tokens
            if output.latency_ms > case.max_latency_ms:
                failures.append(f"latency {output.latency_ms}ms exceeded budget {case.max_latency_ms}ms")
            if output.tokens_used > case.max_tokens:
                failures.append(f"tokens {output.tokens_used} exceeded budget {case.max_tokens}")

            case_passed = not failures
            results.append(
                CaseEvaluationResult(
                    case_id=case.case_id,
                    passed=case_passed,
                    retrieval_recall=recall,
                    grounded_citations_ok=grounded_ok,
                    within_budget=budget_ok,
                    latency_ms=output.latency_ms,
                    failure_reasons=failures,
                )
            )

        passed_count = sum(1 for r in results if r.passed)
        pass_rate = round(passed_count / len(results), 4)
        digest_payload: List[Dict[str, object]] = [
            {
                "case_id": r.case_id,
                "passed": r.passed,
                "recall": r.retrieval_recall,
                "grounded": r.grounded_citations_ok,
                "budget": r.within_budget,
                "latency_ms": r.latency_ms,
            }
            for r in results
        ]
        audit_digest = hashlib.sha256(json.dumps(digest_payload, sort_keys=True).encode("utf-8")).hexdigest()
        return EvaluationReport(
            total_cases=len(results),
            passed_cases=passed_count,
            pass_rate=pass_rate,
            p95_latency_ms=_p95(latencies),
            passed=pass_rate >= self.min_pass_rate,
            audit_digest=audit_digest,
            cases=results,
        )
