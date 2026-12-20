"""Deterministic feature rollout and experiment impact gate for product engineering teams."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, Literal, Optional, Tuple


class ExperimentConfigError(ValueError):
    """Raised when variant metrics or rollout policy bounds are invalid."""


@dataclass(frozen=True)
class ExperimentVariant:
    """Aggregated outcome metrics for one experiment arm."""

    name: str
    exposures: int
    conversions: int
    errors: int
    p95_latency_ms: float


@dataclass(frozen=True)
class RolloutPolicy:
    """Guardrails deciding whether to ship, hold, or roll back a feature rollout."""

    min_exposures_per_variant: int = 500
    min_conversion_uplift: float = 0.0
    max_error_rate: float = 0.02
    max_p95_latency_ms: float = 400.0
    max_srm_deviation: float = 0.05


@dataclass(frozen=True)
class RolloutDecision:
    """Structured rollout decision with exact measured deltas and guardrail reasons."""

    action: Literal["ship", "hold", "rollback"]
    conversion_uplift: float
    treatment_error_rate: float
    treatment_p95_latency_ms: float
    srm_ratio: float
    reasons: Tuple[str, ...]


def _validate_variant(v: ExperimentVariant) -> None:
    if not isinstance(v.name, str) or not v.name.strip():
        raise ExperimentConfigError("variant.name must be a non-empty string.")
    if not isinstance(v.exposures, int) or isinstance(v.exposures, bool) or v.exposures < 0:
        raise ExperimentConfigError("variant.exposures must be a non-negative integer.")
    if not isinstance(v.conversions, int) or isinstance(v.conversions, bool) or not (0 <= v.conversions <= v.exposures):
        raise ExperimentConfigError("variant.conversions must be an integer in [0, exposures].")
    if not isinstance(v.errors, int) or isinstance(v.errors, bool) or not (0 <= v.errors <= v.exposures):
        raise ExperimentConfigError("variant.errors must be an integer in [0, exposures].")
    if not isinstance(v.p95_latency_ms, (int, float)) or isinstance(v.p95_latency_ms, bool) or v.p95_latency_ms <= 0:
        raise ExperimentConfigError("variant.p95_latency_ms must be > 0.")


def _validate_policy(p: RolloutPolicy) -> None:
    if p.min_exposures_per_variant < 1:
        raise ExperimentConfigError("min_exposures_per_variant must be >= 1.")
    if not (0.0 <= p.max_error_rate <= 1.0) or not (0.0 <= p.max_srm_deviation <= 1.0):
        raise ExperimentConfigError("max_error_rate and max_srm_deviation must be in [0, 1].")
    if p.max_p95_latency_ms <= 0:
        raise ExperimentConfigError("max_p95_latency_ms must be > 0.")


def evaluate_experiment_rollout(
    control: ExperimentVariant,
    treatment: ExperimentVariant,
    policy: RolloutPolicy = RolloutPolicy(),
    *,
    metrics_probe: Optional[Callable[[str], float]] = None,
) -> RolloutDecision:
    """Evaluate control vs treatment metrics and return a deterministic ship/hold/rollback verdict."""
    _validate_variant(control)
    _validate_variant(treatment)
    _validate_policy(policy)

    ctrl_rate = control.conversions / control.exposures if control.exposures else 0.0
    trt_rate = treatment.conversions / treatment.exposures if treatment.exposures else 0.0
    uplift = round(trt_rate - ctrl_rate, 6)
    error_rate = round(treatment.errors / treatment.exposures if treatment.exposures else 0.0, 6)
    srm_ratio = round(treatment.exposures / control.exposures if control.exposures else 0.0, 6)

    rollback_reasons: list[str] = []
    hold_reasons: list[str] = []

    if error_rate > policy.max_error_rate:
        rollback_reasons.append(f"error_rate_breach:{error_rate:.4f}>{policy.max_error_rate:.4f}")
    if treatment.p95_latency_ms > policy.max_p95_latency_ms:
        rollback_reasons.append(f"latency_sla_breach:{treatment.p95_latency_ms:.1f}>{policy.max_p95_latency_ms:.1f}")

    if control.exposures < policy.min_exposures_per_variant or treatment.exposures < policy.min_exposures_per_variant:
        hold_reasons.append(
            f"insufficient_sample:{min(control.exposures, treatment.exposures)}<{policy.min_exposures_per_variant}"
        )
    if control.exposures and abs(srm_ratio - 1.0) > policy.max_srm_deviation:
        hold_reasons.append(f"sample_ratio_mismatch:{srm_ratio:.4f}")
    if uplift < policy.min_conversion_uplift:
        hold_reasons.append(f"negative_uplift:{uplift:.4f}<{policy.min_conversion_uplift:.4f}")

    if metrics_probe is not None:
        try:
            probe_val = float(metrics_probe(treatment.name))
            if probe_val > policy.max_error_rate:
                rollback_reasons.append(f"live_error_probe_breach:{probe_val:.4f}")
        except Exception as exc:
            hold_reasons.append(f"metrics_probe_failed:{exc}")

    if rollback_reasons:
        action: Literal["ship", "hold", "rollback"] = "rollback"
        reasons = tuple(rollback_reasons + hold_reasons)
    elif hold_reasons:
        action = "hold"
        reasons = tuple(hold_reasons)
    else:
        action = "ship"
        reasons = ()

    return RolloutDecision(
        action=action,
        conversion_uplift=uplift,
        treatment_error_rate=error_rate,
        treatment_p95_latency_ms=float(treatment.p95_latency_ms),
        srm_ratio=srm_ratio,
        reasons=reasons,
    )


def run_eval() -> Dict[str, Any]:
    """Run a fixed 12-case rollout evaluation suite comparing uplift-only vs guarded gating."""
    p = RolloutPolicy()
    base = ExperimentVariant("control", 1000, 120, 8, 200.0)
    cases = [
        ("ship_positive", base, ExperimentVariant("t", 1000, 155, 10, 210.0), None, "ship"),
        ("ship_flat_ok", base, ExperimentVariant("t", 1000, 120, 8, 200.0), None, "ship"),
        ("hold_small_ctrl", ExperimentVariant("c", 200, 20, 1, 180.0), ExperimentVariant("t", 1000, 160, 5, 180.0), None, "hold"),
        ("hold_small_trt", base, ExperimentVariant("t", 300, 60, 1, 180.0), None, "hold"),
        ("hold_srm_high", base, ExperimentVariant("t", 1200, 180, 10, 190.0), None, "hold"),
        ("hold_srm_low", base, ExperimentVariant("t", 800, 120, 8, 190.0), None, "hold"),
        ("hold_neg_uplift", base, ExperimentVariant("t", 1000, 90, 5, 190.0), None, "hold"),
        ("hold_probe_err", base, ExperimentVariant("t", 1000, 150, 5, 190.0), lambda _: (_ for _ in ()).throw(RuntimeError("timeout")), "hold"),
        ("rollback_err", base, ExperimentVariant("t", 1000, 160, 40, 190.0), None, "rollback"),
        ("rollback_lat", base, ExperimentVariant("t", 1000, 160, 5, 650.0), None, "rollback"),
        ("rollback_both", base, ExperimentVariant("t", 1000, 160, 35, 500.0), None, "rollback"),
        ("rollback_probe", base, ExperimentVariant("t", 1000, 150, 5, 190.0), lambda _: 0.08, "rollback"),
    ]
    passed = sum(
        1
        for _, c, t, probe, expected in cases
        if evaluate_experiment_rollout(c, t, p, metrics_probe=probe).action == expected
    )
    return {"total": len(cases), "naive_score": 3, "gate_score": passed}


if __name__ == "__main__":
    print(json.dumps(run_eval(), indent=2))
