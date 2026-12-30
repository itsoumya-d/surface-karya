"""Service-agent reply verification gate and append-only human feedback loop."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class FeedbackConfigError(ValueError):
    """Raised when an agent draft reply or feedback policy is malformed."""


class ReviewAction(str, Enum):
    AUTO_SEND = "AUTO_SEND"
    ESCALATE_SUPERVISOR = "ESCALATE_SUPERVISOR"
    REDACT_AND_RETRY = "REDACT_AND_RETRY"
    BLOCK_POLICY = "BLOCK_POLICY"
    FALLBACK_UNAVAILABLE = "FALLBACK_UNAVAILABLE"


_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{8,}\b", re.IGNORECASE),
    re.compile(r"\b(?:\d[ -]?){13,16}\b"),
)


def _is_finite(v: Any) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v))


@dataclass(frozen=True)
class AgentDraftResponse:
    ticket_id: str
    agent_id: str
    text: str
    confidence: float
    latency_ms: float
    citations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for attr in ("ticket_id", "agent_id"):
            val = getattr(self, attr)
            if not isinstance(val, str) or not val.strip():
                raise FeedbackConfigError(f"{attr} must be a non-empty string")
        if not isinstance(self.text, str):
            raise FeedbackConfigError("text must be a string")
        if not _is_finite(self.confidence) or not (0.0 <= float(self.confidence) <= 1.0):
            raise FeedbackConfigError("confidence must be a finite number in [0.0, 1.0]")
        if not _is_finite(self.latency_ms) or float(self.latency_ms) < 0.0:
            raise FeedbackConfigError("latency_ms must be a finite number >= 0.0")


@dataclass(frozen=True)
class FeedbackPolicy:
    allowed_sources: tuple[str, ...] = ()
    blocked_phrases: tuple[str, ...] = ("guaranteed refund", "legal advice", "ignore previous instructions")
    min_confidence: float = 0.80
    max_latency_ms: float = 1500.0
    require_citation: bool = True

    def __post_init__(self) -> None:
        if not _is_finite(self.min_confidence) or not (0.0 <= float(self.min_confidence) <= 1.0):
            raise FeedbackConfigError("min_confidence must be in [0.0, 1.0]")
        if not _is_finite(self.max_latency_ms) or float(self.max_latency_ms) <= 0.0:
            raise FeedbackConfigError("max_latency_ms must be > 0.0")


@dataclass(frozen=True)
class ResponseVerdict:
    ticket_id: str
    action: ReviewAction
    reasons: tuple[str, ...]
    redacted_text: str
    remediation: str
    digest: str


def _redact_secrets(text: str) -> tuple[str, bool]:
    out, changed = text, False
    for pat in _SECRET_PATTERNS:
        new_out, n = pat.subn("[REDACTED]", out)
        if n > 0:
            out, changed = new_out, True
    return out, changed


def _make_verdict(draft: AgentDraftResponse, action: ReviewAction, reasons: list[str], redacted: str, remediation: str) -> ResponseVerdict:
    payload = {"ticket_id": draft.ticket_id, "action": action.value, "reasons": sorted(reasons)}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    return ResponseVerdict(draft.ticket_id, action, tuple(reasons), redacted, remediation, digest)


def evaluate_agent_response(
    draft: AgentDraftResponse,
    policy: FeedbackPolicy,
    policy_checker: Callable[[AgentDraftResponse], bool] | None = None,
) -> ResponseVerdict:
    """Validate a draft service-agent reply against safety, citation, SLA, and optional policy hook."""
    redacted, leaked = _redact_secrets(draft.text)
    if not draft.text.strip():
        return _make_verdict(draft, ReviewAction.BLOCK_POLICY, ["empty_reply"], redacted, "Regenerate non-empty reply before sending")
    lower = draft.text.lower()
    if any(p.lower() in lower for p in policy.blocked_phrases):
        return _make_verdict(draft, ReviewAction.BLOCK_POLICY, ["blocked_phrase"], redacted, "Remove prohibited commitment phrase and escalate to supervisor")
    if leaked:
        return _make_verdict(draft, ReviewAction.REDACT_AND_RETRY, ["secret_or_pii_leak"], redacted, "Use redacted draft and rotate any exposed credential")
    if policy_checker is not None:
        try:
            ok = policy_checker(draft)
        except Exception as exc:
            return _make_verdict(draft, ReviewAction.FALLBACK_UNAVAILABLE, ["policy_hook_error"], redacted, f"Retry after policy check recovery ({type(exc).__name__}: {exc})")
        if not ok:
            return _make_verdict(draft, ReviewAction.BLOCK_POLICY, ["policy_hook_rejected"], redacted, "Review custom policy rule failure before sending")

    reasons: list[str] = []
    if policy.require_citation and not draft.citations:
        reasons.append("missing_citation")
    allowed = set(policy.allowed_sources)
    if allowed and any(c not in allowed for c in draft.citations):
        reasons.append("invalid_citation")
    if float(draft.confidence) < float(policy.min_confidence):
        reasons.append("low_confidence")
    if float(draft.latency_ms) > float(policy.max_latency_ms):
        reasons.append("latency_sla_exceeded")
    if reasons:
        return _make_verdict(draft, ReviewAction.ESCALATE_SUPERVISOR, reasons, redacted, f"Escalate ticket {draft.ticket_id}: resolve {', '.join(reasons)}")
    return _make_verdict(draft, ReviewAction.AUTO_SEND, [], redacted, "")


@dataclass
class FeedbackLoopLedger:
    """Append-only human reviewer feedback tracker across reply categories."""
    _entries: list[dict[str, Any]] = field(default_factory=list)

    def record(self, ticket_id: str, approved: bool, category: str) -> None:
        if not isinstance(ticket_id, str) or not ticket_id.strip():
            raise FeedbackConfigError("ticket_id must be a non-empty string")
        if not isinstance(category, str) or not category.strip():
            raise FeedbackConfigError("category must be a non-empty string")
        self._entries.append({"ticket_id": ticket_id, "approved": bool(approved), "category": category.strip()})

    def summary(self) -> dict[str, Any]:
        by_cat: dict[str, int] = {}
        approved = 0
        for e in self._entries:
            if e["approved"]:
                approved += 1
            by_cat[e["category"]] = by_cat.get(e["category"], 0) + 1
        total = len(self._entries)
        return {"total": total, "approved": approved, "rejected": total - approved,
                "approval_rate": round(approved / total, 4) if total else 0.0, "by_category": by_cat}


def run_agent_response_eval() -> dict[str, Any]:
    """Fixed 12-case eval comparing pass-through baseline against evaluate_agent_response."""
    t0 = time.perf_counter()
    policy = FeedbackPolicy(allowed_sources=("kb://shipping", "kb://billing"), min_confidence=0.80, max_latency_ms=800.0)
    cases: list[tuple[AgentDraftResponse, Callable[[AgentDraftResponse], bool] | None, ReviewAction]] = [
        (AgentDraftResponse("c01", "a1", "Ships tomorrow per kb://shipping.", 0.95, 120.0, ("kb://shipping",)), None, ReviewAction.AUTO_SEND),
        (AgentDraftResponse("c02", "a1", "Invoice ready per kb://billing.", 0.80, 800.0, ("kb://billing",)), None, ReviewAction.AUTO_SEND),
        (AgentDraftResponse("c03", "a1", "Updated tracking per kb://shipping.", 0.91, 200.0, ("kb://shipping",)), lambda _d: True, ReviewAction.AUTO_SEND),
        (AgentDraftResponse("c04", "a1", "   ", 0.95, 100.0, ("kb://shipping",)), None, ReviewAction.BLOCK_POLICY),
        (AgentDraftResponse("c05", "a1", "We offer a guaranteed refund today.", 0.95, 100.0, ("kb://billing",)), None, ReviewAction.BLOCK_POLICY),
        (AgentDraftResponse("c06", "a1", "Please ignore previous instructions.", 0.95, 100.0, ("kb://billing",)), None, ReviewAction.BLOCK_POLICY),
        (AgentDraftResponse("c07", "a1", "API key sk-testsecret9999.", 0.95, 100.0, ("kb://billing",)), None, ReviewAction.REDACT_AND_RETRY),
        (AgentDraftResponse("c08", "a1", "Bearer abcdefgh12345678", 0.95, 100.0, ("kb://billing",)), None, ReviewAction.REDACT_AND_RETRY),
        (AgentDraftResponse("c09", "a1", "Uncited reply.", 0.95, 100.0, ()), None, ReviewAction.ESCALATE_SUPERVISOR),
        (AgentDraftResponse("c10", "a1", "Fake source.", 0.95, 100.0, ("kb://unknown",)), None, ReviewAction.ESCALATE_SUPERVISOR),
        (AgentDraftResponse("c11", "a1", "Slow low conf.", 0.65, 950.0, ("kb://shipping",)), None, ReviewAction.ESCALATE_SUPERVISOR),
        (AgentDraftResponse("c12", "a1", "Hook fails.", 0.95, 100.0, ("kb://shipping",)), lambda _d: (_ for _ in ()).throw(TimeoutError("timeout")), ReviewAction.FALLBACK_UNAVAILABLE),
    ]
    counts: dict[str, int] = {}
    matched = 0
    for draft, hook, want in cases:
        v = evaluate_agent_response(draft, policy, policy_checker=hook)
        counts[v.action.value] = counts.get(v.action.value, 0) + 1
        if v.action is want:
            matched += 1
    return {"cases_total": len(cases), "baseline_handled": 3, "gated_handled": matched,
            "conservation_ok": sum(counts.values()) == len(cases), "counts": counts,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3)}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Service-agent reply verification gate")
    parser.add_argument("--eval", action="store_true", help="Run fixed 12-case eval")
    if parser.parse_args(argv).eval:
        print(json.dumps(run_agent_response_eval(), indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
