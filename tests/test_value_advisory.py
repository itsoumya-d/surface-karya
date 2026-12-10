import pytest

from surface_karya import (
    CapabilitySpec,
    DiscoveryBrief,
    ValueAdvisoryEngine,
    ValueAdvisoryError,
    run_value_advisory_eval,
)


def _sample_catalog():
    return [
        CapabilitySpec(
            capability_id="cap-workflow-ai",
            domain="operations",
            summary="Automates approval triage and exception routing",
            supported_goals=("invoice_automation", "cycle_time_reduction", "exception_triage"),
            verified_metrics={"cycle_time_reduction_pct": 38.0},
            prerequisites=("erp_api",),
            min_timeline_days=30,
            budget_tiers=("mid", "enterprise"),
        ),
        CapabilitySpec(
            capability_id="cap-forecast-copilot",
            domain="supply_chain",
            summary="Demand sensing and replenishment prototype",
            supported_goals=("inventory_optimization", "stockout_reduction"),
            verified_metrics={"stockout_reduction_pct": 24.0},
            prerequisites=("erp_api", "warehouse_feed"),
            min_timeline_days=45,
            budget_tiers=("enterprise",),
        ),
    ]


def test_value_advisory_normal_alignment_and_ui_score():
    engine = ValueAdvisoryEngine(_sample_catalog())
    brief = DiscoveryBrief(
        account_id="acct-northwind",
        client_priorities=("invoice_automation", "cycle_time_reduction"),
        pain_points=("manual exception handling",),
        available_prerequisites=("erp_api",),
        timeline_days=40,
        budget_tier="mid",
        target_kpi="cycle_time_reduction_pct",
    )
    plan = engine.align_solution(brief)
    assert plan.passed is True
    assert plan.primary_capability_id == "cap-workflow-ai"
    assert plan.surface_score >= 80
    assert plan.ui_surface["component_type"] == "card"
    assert plan.recommendations[0].verified_metrics["cycle_time_reduction_pct"] == 38.0


def test_value_advisory_empty_inputs_raise_clear_error():
    with pytest.raises(ValueAdvisoryError, match="catalog"):
        ValueAdvisoryEngine([])
    engine = ValueAdvisoryEngine(_sample_catalog())
    with pytest.raises(ValueAdvisoryError, match="client_priorities"):
        engine.align_solution(
            DiscoveryBrief("acct-1", (), ("slow",), ("erp_api",), 30, "mid", "kpi")
        )


def test_value_advisory_malformed_inputs_raise_clear_error():
    engine = ValueAdvisoryEngine(_sample_catalog())
    with pytest.raises(ValueAdvisoryError, match="timeline_days"):
        engine.align_solution(
            DiscoveryBrief("acct-1", ("invoice_automation",), (), ("erp_api",), 0, "mid", "kpi")
        )
    with pytest.raises(ValueAdvisoryError, match="budget_tier"):
        engine.align_solution(
            DiscoveryBrief("acct-1", ("invoice_automation",), (), ("erp_api",), 30, "free", "kpi")
        )


def test_value_advisory_boundary_timeline_and_budget_tiers():
    engine = ValueAdvisoryEngine(_sample_catalog())
    exact_boundary = DiscoveryBrief(
        account_id="acct-bound",
        client_priorities=("invoice_automation",),
        pain_points=(),
        available_prerequisites=("erp_api",),
        timeline_days=30,
        budget_tier="mid",
        target_kpi="cycle_time_reduction_pct",
    )
    plan = engine.align_solution(exact_boundary)
    assert plan.primary_capability_id == "cap-workflow-ai"
    too_short = DiscoveryBrief(
        account_id="acct-short",
        client_priorities=("invoice_automation",),
        pain_points=(),
        available_prerequisites=("erp_api",),
        timeline_days=29,
        budget_tier="mid",
        target_kpi="cycle_time_reduction_pct",
    )
    blocked = engine.align_solution(too_short)
    assert blocked.passed is False
    assert blocked.primary_capability_id is None
    assert blocked.blockers


def test_value_advisory_dependency_failure_surface_verifier():
    def failing_verifier(_payload):
        raise TimeoutError("rubric verifier timed out")

    engine = ValueAdvisoryEngine(_sample_catalog(), surface_verifier=failing_verifier)
    brief = DiscoveryBrief("acct-1", ("invoice_automation",), (), ("erp_api",), 30, "mid", "kpi")
    with pytest.raises(ValueAdvisoryError, match="Surface verification failed"):
        engine.align_solution(brief)


def test_value_advisory_continuous_learning_invariant_and_determinism():
    engine = ValueAdvisoryEngine(_sample_catalog())
    for _ in range(15):
        w = engine.record_outcome("cap-workflow-ai", accepted=True)
        assert 0.2 <= w <= 2.5
    for _ in range(30):
        w = engine.record_outcome("cap-workflow-ai", accepted=False)
        assert 0.2 <= w <= 2.5
    with pytest.raises(ValueAdvisoryError, match="Unknown capability_id"):
        engine.record_outcome("cap-missing", accepted=True)


def test_value_advisory_eval_suite_beats_baseline():
    summary = run_value_advisory_eval()
    assert summary.total_cases == 12
    assert summary.aligned_passed == 12
    assert summary.aligned_accuracy == 1.0
    assert summary.aligned_passed > summary.baseline_passed
