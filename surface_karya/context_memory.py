"""Bounded context-window packer and pinned-goal episodic memory manager."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable, Iterable, Sequence


class ContextMemoryError(ValueError):
    """Raised on invalid memory items, token overflow of pinned goals, or store failures."""


@dataclass(frozen=True)
class MemoryItem:
    item_id: str
    turn_index: int
    role: str
    content: str
    token_count: int
    salience: float = 0.5
    pinned: bool = False


@dataclass(frozen=True)
class ContextWindowSnapshot:
    session_id: str
    selected_items: tuple[MemoryItem, ...]
    evicted_ids: tuple[str, ...]
    used_tokens: int
    max_tokens: int
    goal_retention_rate: float


@dataclass(frozen=True)
class ContextMemoryCase:
    case_id: str
    max_tokens: int
    items: tuple[MemoryItem, ...]


@dataclass(frozen=True)
class ContextMemoryEvalSummary:
    case_count: int
    retained_cases: int
    retention_rate: float
    mean_used_tokens: float


def _make_overflow_case(idx: int) -> ContextMemoryCase:
    return ContextMemoryCase(
        case_id=f"mem-overflow-{idx + 1:02d}",
        max_tokens=100,
        items=(
            MemoryItem(f"pin-{idx}", 0, "system", f"Primary goal & constraint #{idx}", 35, salience=1.0, pinned=True),
            MemoryItem(f"chat-a-{idx}", 1, "user", "Background greeting message", 35, salience=0.2, pinned=False),
            MemoryItem(f"tool-{idx}", 2, "tool", "Structured context lookup output", 30, salience=0.85, pinned=False),
            MemoryItem(f"chat-b-{idx}", 3, "assistant", "Recent proactive follow-up turn", 30, salience=0.75, pinned=False),
        ),
    )


EVAL_CONTEXT_MEMORY_CASES: tuple[ContextMemoryCase, ...] = tuple(_make_overflow_case(i) for i in range(12))


class ContextMemoryManager:
    """Packs bounded context windows while preserving pinned goals and high-salience state."""

    def __init__(
        self,
        max_tokens: int = 2048,
        memory_loader: Callable[[str], Sequence[MemoryItem]] | None = None,
    ) -> None:
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
            raise ContextMemoryError("max_tokens must be a positive integer")
        self._max_tokens = max_tokens
        self._memory_loader = memory_loader

    def pack(self, session_id: str, items: Sequence[MemoryItem]) -> ContextWindowSnapshot:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ContextMemoryError("session_id must be a non-empty string")
        combined = list(items)
        if self._memory_loader is not None:
            try:
                loaded = self._memory_loader(session_id)
                combined.extend(loaded)
            except Exception as exc:
                raise ContextMemoryError(f"memory store failed: {exc}") from exc
        if not combined:
            raise ContextMemoryError("items must be non-empty")

        for item in combined:
            if not isinstance(item.item_id, str) or not item.item_id.strip():
                raise ContextMemoryError("item_id must be non-empty")
            if isinstance(item.token_count, bool) or not isinstance(item.token_count, int) or item.token_count < 0:
                raise ContextMemoryError("token_count must be a non-negative integer")
            if not math.isfinite(item.salience) or not (0.0 <= item.salience <= 1.0):
                raise ContextMemoryError("salience must lie in [0.0, 1.0]")

        pinned = [it for it in combined if it.pinned]
        optional = [it for it in combined if not it.pinned]
        used = sum(it.token_count for it in pinned)
        if used > self._max_tokens:
            raise ContextMemoryError(f"pinned items exceed max_tokens ({used} > {self._max_tokens})")

        selected = list(pinned)
        evicted_ids: list[str] = []
        ranked_optional = sorted(optional, key=lambda x: (-x.salience, -x.turn_index, x.item_id))
        for candidate in ranked_optional:
            if used + candidate.token_count <= self._max_tokens:
                selected.append(candidate)
                used += candidate.token_count
            else:
                evicted_ids.append(candidate.item_id)

        selected_ordered = tuple(sorted(selected, key=lambda x: (x.turn_index, x.item_id)))
        pinned_retained = sum(1 for it in selected_ordered if it.pinned)
        retention_rate = round(pinned_retained / len(pinned), 4) if pinned else 1.0
        return ContextWindowSnapshot(
            session_id=session_id,
            selected_items=selected_ordered,
            evicted_ids=tuple(sorted(evicted_ids)),
            used_tokens=used,
            max_tokens=self._max_tokens,
            goal_retention_rate=retention_rate,
        )


def pack_context_window(
    session_id: str,
    items: Sequence[MemoryItem],
    max_tokens: int = 2048,
    memory_loader: Callable[[str], Sequence[MemoryItem]] | None = None,
) -> ContextWindowSnapshot:
    return ContextMemoryManager(max_tokens=max_tokens, memory_loader=memory_loader).pack(session_id, items)


def run_context_memory_eval(
    cases: Iterable[ContextMemoryCase] = EVAL_CONTEXT_MEMORY_CASES,
) -> tuple[int, int, ContextMemoryEvalSummary]:
    case_list = tuple(cases)
    baseline_retained = 0
    mgr_retained = 0
    used_totals: list[int] = []

    for case in case_list:
        # Naive tail-only FIFO window keeps newest turns backwards until budget fills.
        fifo_used = 0
        fifo_kept: list[MemoryItem] = []
        for it in sorted(case.items, key=lambda x: -x.turn_index):
            if fifo_used + it.token_count <= case.max_tokens:
                fifo_kept.append(it)
                fifo_used += it.token_count
        pinned_total = sum(1 for it in case.items if it.pinned)
        if pinned_total and sum(1 for it in fifo_kept if it.pinned) == pinned_total:
            baseline_retained += 1

        snap = pack_context_window(case.case_id, case.items, max_tokens=case.max_tokens)
        if snap.goal_retention_rate == 1.0 and snap.used_tokens <= case.max_tokens:
            mgr_retained += 1
        used_totals.append(snap.used_tokens)

    summary = ContextMemoryEvalSummary(
        case_count=len(case_list),
        retained_cases=mgr_retained,
        retention_rate=round(mgr_retained / len(case_list), 4) if case_list else 0.0,
        mean_used_tokens=round(sum(used_totals) / len(used_totals), 2) if used_totals else 0.0,
    )
    return baseline_retained, mgr_retained, summary
