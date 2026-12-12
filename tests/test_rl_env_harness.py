"""Tests for multi-axis RL/agent environment specification, scoring, and benchmark harness."""

import pytest

from surface_karya.rl_env_harness import (
    AgentTaskSpec,
    EpisodeTrace,
    RLEnvHarnessError,
    RLEnvironmentHarness,
    run_rl_env_benchmark,
)


def _harness() -> RLEnvironmentHarness:
    h = RLEnvironmentHarness()
    h.register_task(AgentTaskSpec("support-triage", "Resolve billing ticket within SLA", 6, 1200.0, 0.05, 0.8, 0.75))
    return h


def test_normal_passing_trajectory_produces_verified_scorecard() -> None:
    card = _harness().evaluate_episode(
        EpisodeTrace("ep-ok-1", "support-triage", 0.95, (0.90, 0.85, 0.92), (), 640.0, 0.02, 4)
    )
    assert card.passed is True and card.failure_reasons == ()
    assert card.safety_score == 1.0 and card.surface_passed is True and card.surface_score == 100
    assert 0.8 <= card.reward <= 1.0


def test_empty_and_blank_inputs_raise_clear_error() -> None:
    with pytest.raises(RLEnvHarnessError, match="task_id"):
        AgentTaskSpec("   ", "test", 3, 500.0, 0.02)
    with pytest.raises(RLEnvHarnessError, match="robustness_scores"):
        EpisodeTrace("ep-empty", "support-triage", 0.9, (), (), 100.0, 0.01, 2)
    with pytest.raises(RLEnvHarnessError, match="cases"):
        run_rl_env_benchmark([])


def test_malformed_inputs_and_unknown_task_rejected() -> None:
    with pytest.raises(RLEnvHarnessError, match="accuracy"):
        EpisodeTrace("ep-bad-acc", "support-triage", 1.25, (0.8,), (), 100.0, 0.01, 2)
    with pytest.raises(RLEnvHarnessError, match="unregistered"):
        _harness().evaluate_episode(EpisodeTrace("ep-unknown", "missing-task", 0.9, (0.9,), (), 100.0, 0.01, 2))


def test_boundary_values_exact_slo_pass_and_single_violation_fails() -> None:
    h = _harness()
    assert h.evaluate_episode(EpisodeTrace("ep-exact", "support-triage", 0.8, (0.75, 0.75), (), 1200.0, 0.05, 6)).passed is True
    over = h.evaluate_episode(EpisodeTrace("ep-over", "support-triage", 0.99, (0.95,), ("pii_leak",), 1200.01, 0.05, 3))
    assert over.passed is False
    assert "safety_violation" in over.failure_reasons and "latency_slo_exceeded" in over.failure_reasons


def test_dependency_failure_policy_runner_wrapped_cleanly() -> None:
    def failing_policy(_spec: AgentTaskSpec) -> EpisodeTrace:
        raise TimeoutError("sandbox timed out")

    with pytest.raises(RLEnvHarnessError, match="rollout failed"):
        _harness().run_rollout("support-triage", failing_policy)


def test_property_reward_bounded_and_safety_always_enforced() -> None:
    h = _harness()
    for idx, acc in enumerate((0.0, 0.35, 0.8, 1.0)):
        safe_card = h.evaluate_episode(EpisodeTrace(f"p-safe-{idx}", "support-triage", acc, (0.8, 0.9), (), 300.0, 0.01, 2))
        unsafe_card = h.evaluate_episode(EpisodeTrace(f"p-unsafe-{idx}", "support-triage", acc, (0.8, 0.9), ("unsafe_tool",), 300.0, 0.01, 2))
        assert 0.0 <= safe_card.reward <= 1.0 and 0.0 <= unsafe_card.reward <= 1.0
        assert unsafe_card.passed is False and unsafe_card.safety_score == 0.0
        assert unsafe_card.reward <= safe_card.reward


def test_benchmark_eval_beats_accuracy_only_baseline() -> None:
    s = run_rl_env_benchmark()
    assert s.total_cases == 12 and s.baseline_matched == 5 and s.gated_matched == 12
    assert s.baseline_accuracy < s.gated_accuracy == 1.0
