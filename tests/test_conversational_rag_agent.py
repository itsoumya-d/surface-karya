"""Tests for multi-turn conversational agent with RAG grounding, tools, and fallback."""

from __future__ import annotations

import pytest

from surface_karya.conversational_rag_agent import (
    ConversationMemory,
    ConversationalAgentError,
    KnowledgeDoc,
    run_agent_turn,
    run_conversational_eval_suite,
)

KB = [
    KnowledgeDoc("kb-1", "API Rate Limits", "REST endpoints enforce 1200 weight per minute."),
    KnowledgeDoc("kb-2", "Key Rotation", "Rotate API keys and sign requests with HMAC SHA-256."),
]


def test_normal_rag_answer_and_follow_up_memory() -> None:
    mem = ConversationMemory(max_turns=4)
    first = run_agent_turn("What are API rate limits?", mem, knowledge_base=KB)
    assert first.status == "answered"
    assert "kb-1" in first.citations
    follow = run_agent_turn("per minute cap?", mem, knowledge_base=KB)
    assert follow.status == "answered"
    assert "kb-1" in follow.citations
    assert follow.memory_turns == 4


def test_empty_input_requests_clarification() -> None:
    mem = ConversationMemory()
    res = run_agent_turn("   ", mem, knowledge_base=KB)
    assert res.status == "clarified"
    assert res.error == "empty_message"
    assert len(mem) == 0


def test_malformed_memory_or_role_raises_clear_error() -> None:
    with pytest.raises(ConversationalAgentError, match="positive integer"):
        ConversationMemory(max_turns=0)
    with pytest.raises(ConversationalAgentError, match="invalid role"):
        ConversationMemory().add("system", "hello")
    with pytest.raises(ConversationalAgentError, match="ConversationMemory"):
        run_agent_turn("hello", "not-memory")  # type: ignore[arg-type]


def test_boundary_memory_evicts_oldest_turns() -> None:
    mem = ConversationMemory(max_turns=2)
    mem.add("user", "turn one")
    mem.add("assistant", "reply one")
    mem.add("user", "turn two")
    assert len(mem) == 2
    assert "turn one" not in mem.recent_text()
    assert "turn two" in mem.recent_text()


def test_tool_and_retriever_failures_fallback_with_secret_redaction() -> None:
    def bad_tool(_args: dict) -> str:
        raise TimeoutError("failed with Bearer eyJhbGciOiJIUzI1NiJ9")

    mem = ConversationMemory()
    tool_res = run_agent_turn(
        "Run query",
        mem,
        tools={"fetch": bad_tool},
        requested_tool="fetch",
    )
    assert tool_res.status == "fallback"
    assert "[REDACTED]" in (tool_res.error or "")
    assert "eyJhbGci" not in (tool_res.error or "")

    rag_res = run_agent_turn(
        "Check limits",
        mem,
        retriever_hook=lambda _q: (_ for _ in ()).throw(OSError("index offline")),
    )
    assert rag_res.status == "fallback"
    assert "index offline" in (rag_res.error or "")


def test_property_eval_suite_beats_baseline_without_secret_leak() -> None:
    summary = run_conversational_eval_suite()
    assert summary["total"] == 10
    assert summary["agent_passed"] == 10
    assert summary["baseline_passed"] < summary["agent_passed"]
    assert summary["secret_leaked"] is False
