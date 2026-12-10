"""Outcome-driven solution portfolio alignment, value briefs, and learning loop."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .verify_repair import VerificationScore, verify_output

VALID_BUDGET_TIERS = frozenset({"low", "mid", "enterprise"})
MIN_WEIGHT = 0.2
MAX_WEIGHT = 2.5


class ValueAdvisoryError(ValueError):
    """Raised when discovery briefs, portfolio specs, or UI checks are invalid."""


@dataclass(frozen=True)
class CapabilitySpec:
    """Single verified solution portfolio capability with prerequisites and metrics."""

    capability_id: str
    domain: str
    summary: str
    supported_goals: Tuple[str, ...]
    verified_metrics: Dict[str, float]
    prerequisites: Tuple[str, ...] = ()
    min_timeline_days: int = 14
    budget_tiers: Tuple[str, ...] = ("low", "mid", "enterprise")
    demo_component_type: str = "card"


@dataclass(frozen=True)
class DiscoveryBrief:
    """Structured customer needs assessment captured during advisory discovery."""

    account_id: str
    client_priorities: Tuple[str, ...]
    pain_points: Tuple[str, ...]
    available_prerequisites: Tuple[str, ...]
    timeline_days: int
    budget_tier: str
    target_kpi: str


@dataclass(frozen=True)
class AdvisoryRecommendation:
    """Ranked solution capability candidate with constraint status and grounded metrics."""

    capability_id: str
    domain: str
    alignment_score: float
    matched_goals: Tuple[str, ...]
    verified_metrics: Dict[str, float]
    status: str
    blockers: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ValueAlignmentPlan:
    """Complete account advisory brief plus verified Generative UI prototype card."""

    account_id: str
    recommendations: Tuple[AdvisoryRecommendation, ...]
    primary_capability_id: Optional[str]
    ui_surface: Dict[str, Any]
    surface_score: int
    passed: bool
    blockers: Tuple[str, ...]
    plan_digest: str


@dataclass(frozen=True)
class ValueAdvisoryBenchmarkSummary:
    """Before/after benchmark comparing naive keyword matching vs aligned engine."""

    total_cases: int
    baseline_passed: int
    baseline_accuracy: float
    aligned_passed: int
    aligned_accuracy: float


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = (value or "").strip() if isinstance(value, str) else ""
    if not cleaned:
        raise ValueAdvisoryError(f"{field_name} must be a non-empty string")
    return cleaned


def _validate_brief(brief: DiscoveryBrief) -> None:
    _require_non_empty(brief.account_id, "account_id")
    _require_non_empty(brief.target_kpi, "target_kpi")
    if not brief.client_priorities or not all(str(g).strip() for g in brief.client_priorities):
        raise ValueAdvisoryError("client_priorities must contain at least one priority")
    if brief.timeline_days <= 0:
        raise ValueAdvisoryError("timeline_days must be greater than 0")
    if brief.budget_tier not in VALID_BUDGET_TIERS:
        raise ValueAdvisoryError(f"budget_tier must be one of {sorted(VALID_BUDGET_TIERS)}")


class ValueAdvisoryEngine:
    """Ranks feasible portfolio capabilities, updates feedback weights, and validates UI briefs."""

    def __init__(
        self,
        catalog: Sequence[CapabilitySpec],
        surface_verifier: Callable[[Dict[str, Any]], VerificationScore] = verify_output,
        min_surface_score: int = 80,
    ) -> None:
        if not catalog:
            raise ValueAdvisoryError("catalog must contain at least one CapabilitySpec")
        self._catalog: Dict[str, CapabilitySpec] = {}
        self._weights: Dict[str, float] = {}
        for spec in catalog:
            cid = _require_non_empty(spec.capability_id, "capability_id")
            if cid in self._catalog:
                raise ValueAdvisoryError(f"Duplicate capability_id: {cid}")
            if not spec.supported_goals:
                raise ValueAdvisoryError(f"supported_goals cannot be empty for {cid}")
            if spec.min_timeline_days <= 0:
                raise ValueAdvisoryError(f"min_timeline_days must be > 0 for {cid}")
            self._catalog[cid] = spec
            self._weights[cid] = 1.0
        self._verifier = surface_verifier
        self._min_surface_score = min_surface_score

    def record_outcome(self, capability_id: str, accepted: bool, step: float = 0.15) -> float:
        """Update bounded alignment weight ([0.2, 2.5]) from customer engagement outcomes."""
        if capability_id not in self._weights:
            raise ValueAdvisoryError(f"Unknown capability_id: {capability_id}")
        if step <= 0:
            raise ValueAdvisoryError("step must be positive")
        updated = self._weights[capability_id] + (step if accepted else -step)
        bounded = round(max(MIN_WEIGHT, min(MAX_WEIGHT, updated)), 4)
        self._weights[capability_id] = bounded
        return bounded

    def _evaluate_capability(
        self, spec: CapabilitySpec, brief: DiscoveryBrief
    ) -> AdvisoryRecommendation:
        priorities = {p.strip().lower() for p in brief.client_priorities}
        matched = tuple(g for g in spec.supported_goals if g.lower() in priorities)
        blockers: List[str] = []
        avail = {p.strip().lower() for p in brief.available_prerequisites}
        missing = [p for p in spec.prerequisites if p.lower() not in avail]
        if missing:
            blockers.append(f"missing_prerequisites:{','.join(missing)}")
        if brief.timeline_days < spec.min_timeline_days:
            blockers.append(f"timeline_short:{brief.timeline_days}<{spec.min_timeline_days}")
        if brief.budget_tier not in spec.budget_tiers:
            blockers.append(f"budget_mismatch:{brief.budget_tier}")
        overlap = len(matched) / max(1, len(brief.client_priorities))
        kpi_bonus = 0.25 if brief.target_kpi in spec.verified_metrics else 0.0
        score = round((overlap + kpi_bonus) * self._weights[spec.capability_id], 4) if matched else 0.0
        status = "READY" if (matched and not blockers) else "BLOCKED"
        return AdvisoryRecommendation(
            capability_id=spec.capability_id,
            domain=spec.domain,
            alignment_score=score if status == "READY" else 0.0,
            matched_goals=matched,
            verified_metrics=dict(spec.verified_metrics),
            status=status,
            blockers=tuple(blockers),
        )

    def _build_surface(
        self, brief: DiscoveryBrief, primary: Optional[AdvisoryRecommendation]
    ) -> Dict[str, Any]:
        spec = self._catalog[primary.capability_id] if primary else next(iter(self._catalog.values()))
        title = f"{brief.account_id}: {primary.capability_id}" if primary else f"{brief.account_id}: Discovery Review"
        return {
            "surface_id": f"advisory-{brief.account_id}",
            "component_type": spec.demo_component_type if primary else "card",
            "title": title,
            "status": "READY" if primary else "BLOCKED",
            "confidence_score": min(1.0, max(0.2, primary.alignment_score / 1.25)) if primary else 0.35,
            "props": {
                "domain": spec.domain,
                "target_kpi": brief.target_kpi,
                "matched_goals": list(primary.matched_goals) if primary else [],
                "verified_metrics": primary.verified_metrics if primary else {},
            },
        }

    def align_solution(self, brief: DiscoveryBrief) -> ValueAlignmentPlan:
        """Align customer priorities to feasible portfolio capabilities and verify prototype UI."""
        _validate_brief(brief)
        recs = [self._evaluate_capability(spec, brief) for spec in self._catalog.values()]
        recs.sort(key=lambda r: (r.status == "READY", r.alignment_score, r.capability_id), reverse=True)
        ready = [r for r in recs if r.status == "READY"]
        primary = ready[0] if ready else None
        surface = self._build_surface(brief, primary)
        try:
            verdict = self._verifier(surface)
        except Exception as exc:
            raise ValueAdvisoryError(f"Surface verification failed: {exc}") from exc
        top_blockers = recs[0].blockers if (not primary and recs) else ()
        passed = bool(primary is not None and verdict.score >= self._min_surface_score and verdict.passed)
        raw = json.dumps({"account": brief.account_id, "primary": primary.capability_id if primary else None, "score": verdict.score}, sort_keys=True)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return ValueAlignmentPlan(
            account_id=brief.account_id,
            recommendations=tuple(recs),
            primary_capability_id=primary.capability_id if primary else None,
            ui_surface=surface,
            surface_score=int(verdict.score),
            passed=passed,
            blockers=top_blockers,
            plan_digest=digest,
        )


def _naive_keyword_baseline(catalog: Sequence[CapabilitySpec], brief: DiscoveryBrief) -> Optional[str]:
    priorities = {p.lower() for p in brief.client_priorities}
    best_id, best_hits = None, 0
    for spec in catalog:
        hits = sum(1 for g in spec.supported_goals if g.lower() in priorities)
        if hits > best_hits:
            best_id, best_hits = spec.capability_id, hits
    return best_id


def run_value_advisory_eval() -> ValueAdvisoryBenchmarkSummary:
    """Evaluate 12 customer discovery briefs comparing naive matching vs aligned engine."""
    catalog = [
        CapabilitySpec("cap-ap-auto", "finance", "AP triage", ("invoice_automation", "close_speed"), {"cycle_time_pct": 35.0}, ("erp_api",), 21, ("mid", "enterprise")),
        CapabilitySpec("cap-supply-opt", "supply_chain", "Demand sync", ("inventory_optimization", "stockout_reduction"), {"stockout_pct": 22.0}, ("erp_api", "wms_feed"), 35, ("enterprise",)),
        CapabilitySpec("cap-service-ai", "cx", "Ticket router", ("ticket_deflection", "sla_compliance"), {"resolution_pct": 41.0}, ("crm_api",), 14, ("low", "mid", "enterprise")),
        CapabilitySpec("cap-treasury-risk", "finance", "Cashflow guard", ("cash_forecasting", "close_speed"), {"forecast_acc_pct": 19.0}, ("bank_feed",), 28, ("enterprise",)),
    ]
    cases: List[Tuple[DiscoveryBrief, Optional[str]]] = [
        (DiscoveryBrief("a01", ("invoice_automation",), ("late",), ("erp_api",), 30, "mid", "cycle_time_pct"), "cap-ap-auto"),
        (DiscoveryBrief("a02", ("inventory_optimization",), ("gaps",), ("erp_api", "wms_feed"), 40, "enterprise", "stockout_pct"), "cap-supply-opt"),
        (DiscoveryBrief("a03", ("ticket_deflection",), ("backlog",), ("crm_api",), 20, "low", "resolution_pct"), "cap-service-ai"),
        (DiscoveryBrief("a04", ("cash_forecasting",), ("drift",), ("bank_feed",), 30, "enterprise", "forecast_acc_pct"), "cap-treasury-risk"),
        (DiscoveryBrief("a05", ("inventory_optimization", "ticket_deflection"), ("ops",), ("crm_api",), 21, "mid", "resolution_pct"), "cap-service-ai"),
        (DiscoveryBrief("a06", ("invoice_automation",), ("audit",), (), 30, "mid", "cycle_time_pct"), None),
        (DiscoveryBrief("a07", ("inventory_optimization",), ("fast",), ("erp_api", "wms_feed"), 15, "enterprise", "stockout_pct"), None),
        (DiscoveryBrief("a08", ("cash_forecasting", "ticket_deflection"), ("sla",), ("crm_api",), 21, "low", "resolution_pct"), "cap-service-ai"),
        (DiscoveryBrief("a09", ("close_speed",), ("reconcile",), ("bank_feed",), 30, "enterprise", "forecast_acc_pct"), "cap-treasury-risk"),
        (DiscoveryBrief("a10", ("invoice_automation", "sla_compliance"), ("queue",), ("crm_api",), 14, "low", "resolution_pct"), "cap-service-ai"),
        (DiscoveryBrief("a11", ("cash_forecasting",), ("budget",), ("bank_feed",), 35, "low", "forecast_acc_pct"), None),
        (DiscoveryBrief("a12", ("close_speed", "invoice_automation"), ("manual",), ("erp_api",), 25, "mid", "cycle_time_pct"), "cap-ap-auto"),
    ]
    engine = ValueAdvisoryEngine(catalog)
    base_ok = 0
    aligned_ok = 0
    for brief, expected in cases:
        if _naive_keyword_baseline(catalog, brief) == expected:
            base_ok += 1
        plan = engine.align_solution(brief)
        if plan.primary_capability_id == expected and plan.surface_score >= 80:
            aligned_ok += 1
    total = len(cases)
    return ValueAdvisoryBenchmarkSummary(total, base_ok, round(base_ok / total, 4), aligned_ok, round(aligned_ok / total, 4))


if __name__ == "__main__":
    summary = run_value_advisory_eval()
    print(f"baseline={summary.baseline_passed}/{summary.total_cases} ({summary.baseline_accuracy}) -> aligned={summary.aligned_passed}/{summary.total_cases} ({summary.aligned_accuracy})")
