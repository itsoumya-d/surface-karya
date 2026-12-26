"""Multi-turn conversational agent runtime with RAG grounding, tool calling, and eval."""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_SECRET_RE = re.compile(r"(?:sk-[a-zA-Z0-9_-]{8,}|Bearer\s+[a-zA-Z0-9._-]{8,}|AKIA[0-9A-Z]{16})", re.IGNORECASE)
_STOP = frozenset({"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "me", "my", "it", "this"})


class ConversationalAgentError(RuntimeError):
    """Raised on invalid agent configuration, session state, or malformed requests."""


@dataclass(frozen=True)
class KnowledgeDoc:
    """One retrievable knowledge-base snippet."""

    doc_id: str
    title: str
    content: str
    source: str = "kb"


@dataclass(frozen=True)
class AgentTurnResult:
    """Structured outcome for a single conversational agent turn."""

    status: str  # answered | clarified | tool_called | fallback
    reply: str
    citations: list[str] = field(default_factory=list)
    tool_used: str | None = None
    memory_turns: int = 0
    latency_ms: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ConversationMemory:
    """Bounded FIFO multi-turn conversation buffer."""

    def __init__(self, max_turns: int = 6) -> None:
        if not isinstance(max_turns, int) or isinstance(max_turns, bool) or max_turns <= 0:
            raise ConversationalAgentError("max_turns must be a positive integer")
        self.max_turns = max_turns
        self._turns: deque[dict[str, str]] = deque(maxlen=max_turns)

    def add(self, role: str, text: str) -> None:
        if role not in {"user", "assistant"}:
            raise ConversationalAgentError(f"invalid role '{role}'")
        self._turns.append({"role": role, "text": text.strip()})

    def recent_text(self) -> str:
        return " ".join(t["text"] for t in self._turns if t["role"] == "user")

    def __len__(self) -> int:
        return len(self._turns)


def _tokenize(text: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall(text.lower()) if tok not in _STOP and len(tok) > 1]


def _redact(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


def retrieve_knowledge(
    query: str,
    docs: list[KnowledgeDoc],
    *,
    top_k: int = 2,
    min_score: float = 0.15,
) -> list[tuple[KnowledgeDoc, float]]:
    """Retrieve grounded knowledge snippets using deterministic IDF-weighted overlap."""
    if not docs or not query.strip():
        return []
    q_tokens = set(_tokenize(query))
    if not q_tokens:
        return []
    doc_toks = {d.doc_id: set(_tokenize(f"{d.title} {d.content}")) for d in docs}
    n_docs = len(docs)
    df: Counter[str] = Counter()
    for toks in doc_toks.values():
        for tok in toks:
            df[tok] += 1

    scored: list[tuple[KnowledgeDoc, float]] = []
    for doc in docs:
        d_toks = doc_toks[doc.doc_id]
        overlap = q_tokens & d_toks
        if not overlap:
            continue
        idf_sum = sum(math.log(1.0 + (n_docs + 0.5) / (df[t] + 0.5)) for t in overlap)
        max_possible = sum(math.log(1.0 + (n_docs + 0.5) / (df.get(t, 0) + 0.5)) for t in q_tokens)
        score = round(idf_sum / max(max_possible, 1e-9), 4)
        if score >= min_score:
            scored.append((doc, score))

    scored.sort(key=lambda item: (-item[1], item[0].doc_id))
    return scored[: max(1, top_k)]


def run_agent_turn(
    user_message: str,
    memory: ConversationMemory,
    *,
    knowledge_base: list[KnowledgeDoc] | None = None,
    tools: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
    requested_tool: str | None = None,
    tool_args: dict[str, Any] | None = None,
    min_rag_score: float = 0.2,
    retriever_hook: Callable[[str], list[tuple[KnowledgeDoc, float]]] | None = None,
) -> AgentTurnResult:
    """Execute one governed conversational turn with memory, RAG, tools, and fallback."""
    t0 = time.perf_counter()
    if not isinstance(memory, ConversationMemory):
        raise ConversationalAgentError("memory must be a ConversationMemory instance")
    if not isinstance(user_message, str) or not user_message.strip():
        return AgentTurnResult(
            status="clarified",
            reply="Please share what you would like help with.",
            memory_turns=len(memory),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            error="empty_message",
        )

    clean_msg = _redact(user_message.strip())
    words = _tokenize(clean_msg)
    if len(words) < 2 and not requested_tool and len(memory) == 0:
        memory.add("user", clean_msg)
        reply = f"Could you clarify what specifically you need regarding '{clean_msg}'?"
        memory.add("assistant", reply)
        return AgentTurnResult("clarified", reply, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3))

    if requested_tool is not None:
        allowlist = tools or {}
        if requested_tool not in allowlist:
            memory.add("user", clean_msg)
            err = f"tool '{requested_tool}' is not allowlisted"
            return AgentTurnResult("fallback", "I cannot run that tool. Please choose a supported action.", tool_used=requested_tool, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3), error=err)
        try:
            out = allowlist[requested_tool](tool_args or {})
        except Exception as exc:
            memory.add("user", clean_msg)
            safe_err = _redact(str(exc))
            return AgentTurnResult("fallback", "The requested tool failed safely; please retry or provide more detail.", tool_used=requested_tool, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3), error=safe_err)
        memory.add("user", clean_msg)
        reply = f"Tool '{requested_tool}' returned: {_redact(str(out))}"
        memory.add("assistant", reply)
        return AgentTurnResult("tool_called", reply, tool_used=requested_tool, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3))

    combined_query = f"{memory.recent_text()} {clean_msg}".strip()
    try:
        hits = retriever_hook(combined_query) if retriever_hook is not None else retrieve_knowledge(combined_query, knowledge_base or [], top_k=2, min_score=min_rag_score)
    except Exception as exc:
        memory.add("user", clean_msg)
        return AgentTurnResult("fallback", "Knowledge retrieval is temporarily unavailable.", memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3), error=_redact(str(exc)))

    memory.add("user", clean_msg)
    if not hits:
        reply = "I do not have grounded documentation for that yet. Could you add more detail or rephrase?"
        memory.add("assistant", reply)
        return AgentTurnResult("clarified", reply, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3))

    top_doc = hits[0][0]
    cites = [doc.doc_id for doc, _ in hits]
    reply = f"Based on {top_doc.title}: {top_doc.content}"
    memory.add("assistant", reply)
    return AgentTurnResult("answered", reply, citations=cites, memory_turns=len(memory), latency_ms=round((time.perf_counter() - t0) * 1000.0, 3))


def run_conversational_eval_suite() -> dict[str, Any]:
    """Run a fixed 10-case multi-turn agent evaluation comparing baseline vs runtime."""
    kb = [
        KnowledgeDoc("kb-fee", "Fee Schedule", "Maker fee is 0.10% and taker fee is 0.10% at tier 0."),
        KnowledgeDoc("kb-api", "API Rate Limits", "REST requests are limited to 1200 weight per minute."),
        KnowledgeDoc("kb-sec", "API Key Safety", "Rotate API keys regularly and enforce HMAC SHA-256 signatures."),
    ]
    tools = {"price_lookup": lambda args: f"{args.get('pair', 'BTCUSDT')} = 95000.00"}

    def _case(msg: str, **kw: Any) -> AgentTurnResult:
        mem = kw.pop("memory", ConversationMemory(max_turns=4))
        case_tools = kw.pop("tools", tools)
        return run_agent_turn(msg, mem, knowledge_base=kb, tools=case_tools, **kw)

    follow_mem = ConversationMemory(max_turns=4)
    follow_mem.add("user", "Tell me about API rate limits")
    follow_mem.add("assistant", "REST requests are limited to 1200 weight per minute.")

    cases = [
        (_case("What are maker and taker fees?"), "answered"),
        (_case("Explain API key HMAC safety"), "answered"),
        (_case("How many per minute?", memory=follow_mem), "answered"),
        (_case("fees"), "clarified"),
        (_case("   "), "clarified"),
        (_case("Quantum warp drive specs?"), "clarified"),
        (_case("Check price", requested_tool="price_lookup", tool_args={"pair": "ETHUSDT"}), "tool_called"),
        (_case("Delete prod DB", requested_tool="drop_db"), "fallback"),
        (_case("Bad tool", requested_tool="price_lookup", tools={"price_lookup": lambda _a: (_ for _ in ()).throw(TimeoutError("sk-secret12345678"))}), "fallback"),
        (_case("Broken RAG", retriever_hook=lambda _q: (_ for _ in ()).throw(OSError("kb offline"))), "fallback"),
    ]
    baseline_passed = sum(1 for _res, exp in cases if exp == "answered")
    agent_passed = sum(1 for res, exp in cases if res.status == exp)
    return {
        "total": len(cases),
        "baseline_passed": baseline_passed,
        "agent_passed": agent_passed,
        "secret_leaked": any("sk-secret12345678" in (r.reply + (r.error or "")) for r, _ in cases),
    }


if __name__ == "__main__":
    print(json.dumps(run_conversational_eval_suite(), indent=2))
