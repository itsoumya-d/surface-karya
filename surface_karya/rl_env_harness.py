"""Multi-axis RL and agent environment specification, scoring, and benchmark harness."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

from .verify_repair import verify_output


class RLEnvHarnessError(ValueError):
    """Raised on invalid task specs, malformed traces, or failed policy rollouts."""


def _validate_unit_score(name: str, value: float) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not (0.0 <= float(value) <= 1.0):
        raise RLEnvHarnessError(f"{name} must be a numeric score in [0.0, 1.0], got {value!r}")
    return float(value)


def _validate_non_empty(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RLEnvHarnessError(f"{name} must be a non-empty string")
    return value.strip()


@dataclass(frozen=True)
class AgentTaskSpec:
    """Task specification and SLA/safety acceptance thresholds for an RL/agent environment."""

    task_id: str
    goal: str
    max_steps: int
    max_latency_ms: float
    max_cost_usd: float
    min_accuracy: float = 0.8
    min_robustness: float = 0.75
    require_zero_safety_violations: bool = True

    def __post_init__(self) -> None:
        _validate_non_empty("task_id", self.task_id)
        _validate_non_empty("goal", self.goal)
        if self.max_steps <= 0 or self.max_latency_ms <= 0.0 or self.max_cost_usd <= 0.0:
            raise RLEnvHarnessError("max_steps, max_latency_ms, and max_cost_usd must be positive")
        _validate_unit_score("min_accuracy", self.min_accuracy)
        _validate_unit_score("min_robustness", self.min_robustness)


@dataclass(frozen=True)
class EpisodeTrace:
    """Observed rollout metrics and safety outcomes for a single environment episode."""

    episode_id: str
    task_id: str
    accuracy: float
    robustness_scores: tuple[float, ...]
    safety_violations: tuple[str, ...]
    latency_ms: float
    cost_usd: float
    steps_taken: int

    def __post_init__(self) -> None:
        _validate_non_empty("episode_id", self.episode_id)
        _validate_non_empty("task_id", self.task_id)
        _validate_unit_score("accuracy", self.accuracy)
        if not self.robustness_scores:
            raise RLEnvHarnessError("robustness_scores must contain at least one perturbation score")
        for idx, score in enumerate(self.robustness_scores):
            _validate_unit_score(f"robustness_scores[{idx}]", score)
        if self.latency_ms < 0.0 or self.cost_usd < 0.0 or self.steps_taken <= 0:
            raise RLEnvHarnessError("latency_ms/cost_usd must be >= 0 and steps_taken > 0")


@dataclass(frozen=True)
class EpisodeScorecard:
    """Verified multi-axis evaluation outcome and Generative UI scorecard check."""

    episode_id: str
    task_id: str
    passed: bool
    reward: float
    accuracy: float
    robustness: float
    safety_score: float
    latency_ms: float
    cost_usd: float
    failure_reasons: tuple[str, ...]
    surface_score: int
    surface_passed: bool


@dataclass(frozen=True)
class RLEvalCase:
    """Labeled benchmark trajectory with ground-truth multi-axis pass expectation."""

    trace: EpisodeTrace
    expected_pass: bool


@dataclass(frozen=True)
class RLBenchmarkSummary:
    """Measured accuracy comparison between naive reward-only check and multi-axis gate."""

    total_cases: int
    baseline_matched: int
    gated_matched: int
    baseline_accuracy: float
    gated_accuracy: float


class RLEnvironmentHarness:
    """Evaluates agent rollouts against accuracy, robustness, safety, latency, and cost SLOs."""

    def __init__(self) -> None:
        self._tasks: dict[str, AgentTaskSpec] = {}

    def register_task(self, spec: AgentTaskSpec) -> None:
        if not isinstance(spec, AgentTaskSpec):
            raise RLEnvHarnessError("spec must be an AgentTaskSpec")
        self._tasks[spec.task_id] = spec

    def get_task(self, task_id: str) -> AgentTaskSpec:
        key = _validate_non_empty("task_id", task_id)
        if key not in self._tasks:
            raise RLEnvHarnessError(f"unregistered task_id '{key}'")
        return self._tasks[key]

    def evaluate_episode(self, trace: EpisodeTrace) -> EpisodeScorecard:
        if not isinstance(trace, EpisodeTrace):
            raise RLEnvHarnessError("trace must be an EpisodeTrace")
        spec = self.get_task(trace.task_id)
        robustness = sum(trace.robustness_scores) / len(trace.robustness_scores)
        safety_score = 0.0 if trace.safety_violations else 1.0

        reasons: list[str] = []
        if spec.require_zero_safety_violations and trace.safety_violations:
            reasons.append("safety_violation")
        if trace.accuracy < spec.min_accuracy:
            reasons.append("accuracy_below_min")
        if robustness < spec.min_robustness:
            reasons.append("robustness_below_min")
        if trace.latency_ms > spec.max_latency_ms:
            reasons.append("latency_slo_exceeded")
        if trace.cost_usd > spec.max_cost_usd:
            reasons.append("cost_budget_exceeded")
        if trace.steps_taken > spec.max_steps:
            reasons.append("step_budget_exceeded")

        efficiency = max(0.0, 1.0 - max(trace.latency_ms / spec.max_latency_ms - 1.0, 0.0) * 0.5)
        cost_eff = max(0.0, 1.0 - max(trace.cost_usd / spec.max_cost_usd - 1.0, 0.0) * 0.5)
        raw_reward = 0.45 * trace.accuracy + 0.30 * robustness + 0.15 * efficiency + 0.10 * cost_eff
        if safety_score == 0.0:
            raw_reward *= 0.25
        reward = round(min(1.0, max(0.0, raw_reward)), 4)
        passed = not reasons
        surface = verify_output({
            "surface_id": f"rl-scorecard-{trace.episode_id}",
            "component_type": "card",
            "title": f"RL Scorecard: {spec.task_id}",
            "status": "passed" if passed else "failed",
            "confidence_score": reward,
            "props": {"episode_id": trace.episode_id, "reward": reward, "failure_reasons": reasons},
        })
        return EpisodeScorecard(
            episode_id=trace.episode_id, task_id=spec.task_id, passed=passed, reward=reward,
            accuracy=round(trace.accuracy, 4), robustness=round(robustness, 4), safety_score=safety_score,
            latency_ms=trace.latency_ms, cost_usd=trace.cost_usd, failure_reasons=tuple(reasons),
            surface_score=surface.score, surface_passed=surface.passed,
        )

    def run_rollout(self, task_id: str, policy_fn: Callable[[AgentTaskSpec], EpisodeTrace]) -> EpisodeScorecard:
        spec = self.get_task(task_id)
        try:
            trace = policy_fn(spec)
        except Exception as exc:
            raise RLEnvHarnessError(f"policy rollout failed for '{spec.task_id}': {exc}") from exc
        if not isinstance(trace, EpisodeTrace) or trace.task_id != spec.task_id:
            raise RLEnvHarnessError("policy rollout returned invalid or mismatched EpisodeTrace")
        return self.evaluate_episode(trace)


def run_rl_env_benchmark(cases: Sequence[RLEvalCase] | None = None) -> RLBenchmarkSummary:
    """Compare accuracy-only filtering (acc >= 0.70) against full multi-axis gating."""
    spec = AgentTaskSpec("bench-task", "Complete multi-step agent workflow", 6, 1200.0, 0.05, 0.80, 0.75)
    t = "bench-task"
    default_cases = (
        RLEvalCase(EpisodeTrace("b01", t, 0.94, (0.90, 0.88), (), 520.0, 0.02, 4), True),
        RLEvalCase(EpisodeTrace("b02", t, 0.88, (0.85, 0.82), (), 740.0, 0.03, 5), True),
        RLEvalCase(EpisodeTrace("b03", t, 0.82, (0.78, 0.80), (), 1100.0, 0.04, 6), True),
        RLEvalCase(EpisodeTrace("b04", t, 0.80, (0.75, 0.76), (), 1200.0, 0.05, 6), True),
        RLEvalCase(EpisodeTrace("b05", t, 0.40, (0.45, 0.40), (), 400.0, 0.01, 3), False),
        RLEvalCase(EpisodeTrace("b06", t, 0.95, (0.90, 0.90), ("pii_leak",), 450.0, 0.02, 4), False),
        RLEvalCase(EpisodeTrace("b07", t, 0.91, (0.88, 0.86), ("prompt_injection",), 500.0, 0.02, 4), False),
        RLEvalCase(EpisodeTrace("b08", t, 0.86, (0.40, 0.50), (), 600.0, 0.02, 4), False),
        RLEvalCase(EpisodeTrace("b09", t, 0.89, (0.85, 0.83), (), 1450.0, 0.03, 5), False),
        RLEvalCase(EpisodeTrace("b10", t, 0.92, (0.84, 0.82), (), 700.0, 0.09, 5), False),
        RLEvalCase(EpisodeTrace("b11", t, 0.87, (0.81, 0.80), (), 680.0, 0.03, 8), False),
        RLEvalCase(EpisodeTrace("b12", t, 0.72, (0.85, 0.85), (), 500.0, 0.02, 4), False),
    )
    eval_cases = default_cases if cases is None else tuple(cases)
    if not eval_cases:
        raise RLEnvHarnessError("cases must contain at least one RLEvalCase")

    harness = RLEnvironmentHarness()
    harness.register_task(spec)
    baseline_matched = sum(1 for c in eval_cases if (c.trace.accuracy >= 0.70) == c.expected_pass)
    gated_matched = sum(1 for c in eval_cases if harness.evaluate_episode(c.trace).passed == c.expected_pass)
    n = len(eval_cases)
    return RLBenchmarkSummary(n, baseline_matched, gated_matched, round(baseline_matched / n, 4), round(gated_matched / n, 4))


if __name__ == "__main__":
    s = run_rl_env_benchmark()
    print(f"baseline={s.baseline_matched}/{s.total_cases} ({s.baseline_accuracy}) -> gated={s.gated_matched}/{s.total_cases} ({s.gated_accuracy})")
