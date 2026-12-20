"""Tests for surface_karya.experiment_rollout_gate."""

from __future__ import annotations

import pytest

from surface_karya.experiment_rollout_gate import (
    ExperimentConfigError,
    ExperimentVariant,
    RolloutPolicy,
    evaluate_experiment_rollout,
    run_eval,
)


def _control() -> ExperimentVariant:
    return ExperimentVariant(
        name="control",
        exposures=1000,
        conversions=120,
        errors=8,
        p95_latency_ms=210.0,
    )


def _treatment(**overrides: float | int | str) -> ExperimentVariant:
    base: dict[str, float | int | str] = {
        "name": "treatment",
        "exposures": 1000,
        "conversions": 150,
        "errors": 9,
        "p95_latency_ms": 225.0,
    }
    base.update(overrides)
    return ExperimentVariant(**base)  # type: ignore[arg-type]


def test_normal_case_ships_positive_healthy_variant() -> None:
    decision = evaluate_experiment_rollout(_control(), _treatment(), RolloutPolicy())
    assert decision.action == "ship"
    assert decision.reasons == ()
    assert decision.conversion_uplift == pytest.approx(0.03, abs=1e-4)
    assert decision.srm_ratio == pytest.approx(1.0, abs=1e-4)


def test_empty_input_raises_clear_error() -> None:
    with pytest.raises(ExperimentConfigError, match="non-empty"):
        evaluate_experiment_rollout(
            ExperimentVariant("", 1000, 100, 1, 100.0),
            _treatment(),
        )


def test_malformed_input_counts_and_latency_rejected() -> None:
    with pytest.raises(ExperimentConfigError, match="conversions"):
        evaluate_experiment_rollout(_control(), _treatment(conversions=1200))
    with pytest.raises(ExperimentConfigError, match="errors"):
        evaluate_experiment_rollout(_control(), _treatment(errors=-1))
    with pytest.raises(ExperimentConfigError, match="p95_latency_ms"):
        evaluate_experiment_rollout(_control(), _treatment(p95_latency_ms=0.0))


def test_boundary_sample_size_and_srm_hold_verdict() -> None:
    small = evaluate_experiment_rollout(
        ExperimentVariant("control", 499, 50, 2, 180.0),
        ExperimentVariant("treatment", 499, 75, 2, 180.0),
        RolloutPolicy(min_exposures_per_variant=500),
    )
    assert small.action == "hold"
    assert any("insufficient_sample" in r for r in small.reasons)

    srm = evaluate_experiment_rollout(
        _control(),
        _treatment(exposures=1200),
        RolloutPolicy(max_srm_deviation=0.05),
    )
    assert srm.action == "hold"
    assert any("sample_ratio_mismatch" in r for r in srm.reasons)


def test_dependency_probe_failure_and_rollback_guardrails() -> None:
    def broken_probe(_: str) -> float:
        raise RuntimeError("metrics store timeout")

    decision = evaluate_experiment_rollout(
        _control(),
        _treatment(),
        RolloutPolicy(),
        metrics_probe=broken_probe,
    )
    assert decision.action == "hold"
    assert any("metrics_probe_failed" in r for r in decision.reasons)

    regress = evaluate_experiment_rollout(
        _control(),
        _treatment(errors=35, p95_latency_ms=520.0),
        RolloutPolicy(max_error_rate=0.02, max_p95_latency_ms=400.0),
    )
    assert regress.action == "rollback"
    assert any("error_rate_breach" in r for r in regress.reasons)
    assert any("latency_sla_breach" in r for r in regress.reasons)


def test_property_verdict_is_deterministic_and_eval_improves_score() -> None:
    a = evaluate_experiment_rollout(_control(), _treatment(), RolloutPolicy())
    b = evaluate_experiment_rollout(_control(), _treatment(), RolloutPolicy())
    assert a == b

    report = run_eval()
    assert report["total"] == 12
    assert report["naive_score"] < report["gate_score"]
    assert report["gate_score"] == 12
