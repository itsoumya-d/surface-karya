import pytest

from surface_karya import (
    ContextMemoryCase,
    ContextMemoryError,
    ContextMemoryManager,
    EVAL_CONTEXT_MEMORY_CASES,
    MemoryItem,
    pack_context_window,
    run_context_memory_eval,
)


def test_normal_pin_preserving_packing_and_benchmark() -> None:
    mgr = ContextMemoryManager(max_tokens=120)
    items = (
        MemoryItem("goal-1", 0, "system", "Book flight to Singapore under SGD 800", 60, salience=1.0, pinned=True),
        MemoryItem("chat-2", 1, "user", "Small talk greeting", 40, salience=0.2, pinned=False),
        MemoryItem("tool-3", 2, "tool", "Found SQ flight SGD 620 direct", 50, salience=0.9, pinned=False),
    )
    snap = mgr.pack("sess-act-01", items)
    assert snap.used_tokens == 110
    assert snap.used_tokens <= 120
    assert [it.item_id for it in snap.selected_items] == ["goal-1", "tool-3"]
    assert snap.evicted_ids == ("chat-2",)
    assert snap.goal_retention_rate == pytest.approx(1.0)

    baseline_score, mgr_score, summary = run_context_memory_eval(EVAL_CONTEXT_MEMORY_CASES)
    assert len(EVAL_CONTEXT_MEMORY_CASES) == 12
    assert baseline_score == 0
    assert mgr_score == 12
    assert summary.retention_rate == pytest.approx(1.0)
    assert summary.case_count == 12


def test_empty_session_and_items_raises() -> None:
    mgr = ContextMemoryManager(max_tokens=100)
    with pytest.raises(ContextMemoryError, match="session_id"):
        mgr.pack("  ", (MemoryItem("a", 0, "user", "hi", 10),))
    with pytest.raises(ContextMemoryError, match="items"):
        mgr.pack("sess-empty", ())
    with pytest.raises(ContextMemoryError, match="max_tokens"):
        ContextMemoryManager(max_tokens=0)


def test_malformed_memory_items_rejected() -> None:
    with pytest.raises(ContextMemoryError, match="token_count"):
        pack_context_window("s1", (MemoryItem("m1", 0, "user", "x", -5),), max_tokens=100)
    with pytest.raises(ContextMemoryError, match="salience"):
        pack_context_window("s1", (MemoryItem("m1", 0, "user", "x", 10, salience=1.5),), max_tokens=100)
    with pytest.raises(ContextMemoryError, match="pinned items exceed"):
        pack_context_window("s1", (MemoryItem("p1", 0, "system", "huge", 150, pinned=True),), max_tokens=100)


def test_exact_token_budget_boundary() -> None:
    exact_items = (
        MemoryItem("p1", 0, "system", "Pin goal", 50, salience=1.0, pinned=True),
        MemoryItem("c2", 1, "assistant", "Recent reply", 50, salience=0.8, pinned=False),
    )
    snap_fit = pack_context_window("s-fit", exact_items, max_tokens=100)
    assert snap_fit.used_tokens == 100
    assert snap_fit.evicted_ids == ()

    over_items = (
        MemoryItem("p1", 0, "system", "Pin goal", 50, salience=1.0, pinned=True),
        MemoryItem("c2", 1, "assistant", "Recent reply", 51, salience=0.8, pinned=False),
    )
    snap_evict = pack_context_window("s-over", over_items, max_tokens=100)
    assert snap_evict.used_tokens == 50
    assert snap_evict.evicted_ids == ("c2",)


def test_memory_store_loader_failure_wrapped() -> None:
    def failing_loader(_sid: str) -> tuple[MemoryItem, ...]:
        raise TimeoutError("vector memory backend timed out")

    mgr = ContextMemoryManager(max_tokens=200, memory_loader=failing_loader)
    with pytest.raises(ContextMemoryError, match="memory store failed"):
        mgr.pack("s-fail", (MemoryItem("u1", 0, "user", "Remind me", 20, pinned=True),))


def test_conservation_and_determinism_invariants() -> None:
    items = (
        MemoryItem("g1", 0, "system", "Pinned constraint", 40, salience=1.0, pinned=True),
        MemoryItem("c2", 1, "user", "Filler 1", 35, salience=0.1, pinned=False),
        MemoryItem("c3", 2, "tool", "API lookup", 45, salience=0.9, pinned=False),
        MemoryItem("c4", 3, "assistant", "Draft", 30, salience=0.6, pinned=False),
    )
    first = pack_context_window("s-inv", items, max_tokens=100)
    second = pack_context_window("s-inv", items, max_tokens=100)
    assert first == second
    assert first.used_tokens <= 100
    assert len(first.selected_items) + len(first.evicted_ids) == len(items)
    assert isinstance(EVAL_CONTEXT_MEMORY_CASES[0], ContextMemoryCase)
