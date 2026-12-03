"""Tests for versioned prompt rendering, RAG context assembly, and experiment evaluation."""

from __future__ import annotations

import pytest

from surface_karya.prompt_orchestrator import (
    ContextChunk,
    EvalSample,
    PromptOrchestrationError,
    PromptTemplate,
    assemble_rag_context,
    evaluate_prompt_variants,
    render_versioned_prompt,
)


def test_1_normal_case_render_and_rag_assembly():
    """1. Normal case: packs highest-relevance chunks in token budget and renders required vars."""
    tpl = PromptTemplate(
        template_id="agent_triage",
        version="v2",
        template="Role: {role}\nTask: {task}\nContext:\n{context}",
        required_vars=("role", "task"),
    )
    chunks = (
        ContextChunk("doc-low", "irrelevant chatter", relevance_score=0.25, token_estimate=20),
        ContextChunk("doc-a", "Python FastAPI service guidelines.", relevance_score=0.92, token_estimate=40),
        ContextChunk("doc-b", "Timeout budget is 300ms.", relevance_score=0.81, token_estimate=30),
    )
    rendered = render_versioned_prompt(
        tpl,
        {"role": "reviewer", "task": "summarize constraints"},
        chunks=chunks,
        max_context_tokens=80,
        min_relevance=0.5,
    )
    assert rendered.included_doc_ids == ("doc-a", "doc-b")
    assert rendered.dropped_doc_ids == ("doc-low",)
    assert rendered.used_context_tokens == 70
    assert "[doc-a] Python FastAPI service guidelines." in rendered.text
    assert "Role: reviewer" in rendered.text


def test_2_empty_input_rejected():
    """2. Empty input: empty template or blank required variable raises PromptOrchestrationError."""
    tpl = PromptTemplate("t1", "v1", "Hi {name}", ("name",))
    with pytest.raises(PromptOrchestrationError, match="missing or empty"):
        render_versioned_prompt(tpl, {"name": "   "})
    with pytest.raises(PromptOrchestrationError, match="non-empty"):
        PromptTemplate("t1", "v1", "   ", ()).validate()


def test_3_malformed_input_rejected():
    """3. Malformed input: out-of-range relevance or non-positive token estimate raises clearly."""
    bad_chunk = ContextChunk("doc-bad", "text", relevance_score=1.5, token_estimate=10)
    with pytest.raises(PromptOrchestrationError, match="relevance_score"):
        assemble_rag_context((bad_chunk,), max_tokens=100)
    with pytest.raises(PromptOrchestrationError, match="max_tokens"):
        assemble_rag_context((), max_tokens=0)


def test_4_boundary_exact_token_budget_and_threshold():
    """4. Boundary value: chunk matching exact remaining budget and exact min_relevance is included."""
    chunks = (
        ContextChunk("doc-exact", "Boundary fact.", relevance_score=0.5, token_estimate=50),
        ContextChunk("doc-over", "Exceeds budget.", relevance_score=0.49, token_estimate=10),
    )
    text, included, dropped, used = assemble_rag_context(chunks, max_tokens=50, min_relevance=0.5)
    assert included == ("doc-exact",)
    assert dropped == ("doc-over",)
    assert used == 50
    assert "Boundary fact." in text


def test_5_dependency_executor_failure_raises_clear_error():
    """5. Dependency failure: upstream model/executor exception wraps cleanly in PromptOrchestrationError."""
    tpl = PromptTemplate("t1", "v1", "Q: {q}\n{context}", ("q",))
    samples = (EvalSample("s1", {"q": "status"}, (), ("ok",), ()),)

    def failing_model(_rendered, _sample):
        raise TimeoutError("upstream inference timeout after 2000ms")

    with pytest.raises(PromptOrchestrationError, match="executor failed.*upstream inference timeout"):
        evaluate_prompt_variants({"v1": tpl}, samples, failing_model)


def test_6_property_token_budget_and_dedup_invariant():
    """6. Property: used tokens never exceed max_tokens and duplicate doc_ids never repeat."""
    chunks = tuple(
        ContextChunk(f"doc-{i % 4}", f"Payload {i}", relevance_score=0.6 + (i % 4) * 0.08, token_estimate=35)
        for i in range(12)
    )
    for limit in (20, 35, 70, 120):
        _text, included, dropped, used = assemble_rag_context(chunks, max_tokens=limit, min_relevance=0.5)
        assert used <= limit
        assert len(included) == len(set(included))
        assert set(included).isdisjoint(set(dropped))


def test_7_experiment_eval_baseline_vs_grounded_candidate():
    """7. Fixed 10-case RAG experiment measures 0/10 baseline -> 10/10 grounded pass rate."""
    baseline = PromptTemplate("eval", "v1", "Answer directly for {topic}", ("topic",))
    candidate = PromptTemplate("eval", "v2", "Topic: {topic}\nGrounded context:\n{context}", ("topic",))
    samples = tuple(
        EvalSample(
            sample_id=f"case-{i}",
            variables={"topic": f"policy-{i}"},
            chunks=(
                ContextChunk(f"doc-{i}", f"Rule {i} verified threshold={10 + i}", 0.95, 25),
                ContextChunk(f"noise-{i}", "Stale unverified blog note", 0.20, 25),
            ),
            expected_terms=(f"threshold={10 + i}",),
            required_citations=(f"doc-{i}",),
        )
        for i in range(10)
    )

    def deterministic_executor(rendered, sample):
        if "Grounded context:" not in rendered.text:
            return f"Unverified guess for {sample.variables['topic']}"
        return f"Confirmed: {rendered.text}"

    results = evaluate_prompt_variants(
        {"baseline_ungrounded": baseline, "grounded_v2": candidate},
        samples,
        deterministic_executor,
        max_context_tokens=60,
        min_relevance=0.5,
    )
    by_name = {r.variant_name: r for r in results}
    assert by_name["baseline_ungrounded"].passed_cases == 0
    assert by_name["baseline_ungrounded"].pass_rate == 0.0
    assert by_name["grounded_v2"].passed_cases == 10
    assert by_name["grounded_v2"].pass_rate == 1.0
    assert results[0].variant_name == "grounded_v2"
