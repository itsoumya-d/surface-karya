"""Automated model quality, regression, fairness, and latency/cost benchmark evaluator."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple


class EvalBenchmarkError(ValueError):
    """Raised when benchmark inputs or files are empty, unreadable, or malformed."""


@dataclass(frozen=True)
class BenchmarkThresholds:
    min_accuracy: float = 0.85
    max_accuracy_drop: float = 0.03
    max_fairness_gap: float = 0.10
    max_p95_latency_ms: float = 1500.0
    max_avg_cost_usd: float = 0.02


@dataclass(frozen=True)
class BenchmarkReport:
    prompt_version: str
    total_cases: int
    accuracy: float
    baseline_accuracy: Optional[float]
    accuracy_delta: Optional[float]
    group_pass_rates: Dict[str, float]
    fairness_gap: float
    p95_latency_ms: float
    avg_cost_usd: float
    decision: str
    reasons: Tuple[str, ...]


def _round4(value: float) -> float:
    return round(value, 4)


def _require_binary(value: Any, field: str, idx: int) -> int:
    if isinstance(value, bool) or value not in (0, 1):
        raise EvalBenchmarkError(f"cases[{idx}].{field} must be binary (0 or 1).")
    return int(value)


def _require_nonneg_float(value: Any, field: str, idx: int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0.0:
        raise EvalBenchmarkError(f"cases[{idx}].{field} must be a finite non-negative number.")
    return float(value)


def _percentile(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = max(0, min(len(sorted_vals) - 1, math.ceil(pct * len(sorted_vals)) - 1))
    return _round4(sorted_vals[pos])


def evaluate_model_benchmark(
    cases: Sequence[Mapping[str, Any]],
    thresholds: Optional[BenchmarkThresholds] = None,
    baseline_accuracy: Optional[float] = None,
) -> BenchmarkReport:
    """Score quality, regression delta, group fairness gap, p95 latency, and mean cost."""
    if not isinstance(cases, Sequence) or isinstance(cases, (str, bytes)) or len(cases) == 0:
        raise EvalBenchmarkError("Benchmark cases must be a non-empty sequence.")
    limits = thresholds or BenchmarkThresholds()
    if baseline_accuracy is not None:
        if isinstance(baseline_accuracy, bool) or not isinstance(baseline_accuracy, (int, float)) or not (0.0 <= float(baseline_accuracy) <= 1.0):
            raise EvalBenchmarkError("baseline_accuracy must be within [0.0, 1.0].")

    correct = 0
    latencies: List[float] = []
    costs: List[float] = []
    group_hits: Dict[str, List[int]] = {}
    prompt_version = "unspecified"

    for idx, row in enumerate(cases):
        if not isinstance(row, Mapping):
            raise EvalBenchmarkError(f"cases[{idx}] must be a mapping.")
        expected = _require_binary(row.get("expected_label"), "expected_label", idx)
        predicted = _require_binary(row.get("predicted_label"), "predicted_label", idx)
        group_raw = row.get("group")
        if not isinstance(group_raw, str) or not group_raw.strip():
            raise EvalBenchmarkError(f"cases[{idx}].group must be a non-empty string.")
        group = group_raw.strip().lower()
        latencies.append(_require_nonneg_float(row.get("latency_ms"), "latency_ms", idx))
        costs.append(_require_nonneg_float(row.get("cost_usd"), "cost_usd", idx))
        pv = row.get("prompt_version")
        if isinstance(pv, str) and pv.strip():
            prompt_version = pv.strip()

        hit = 1 if expected == predicted else 0
        correct += hit
        group_hits.setdefault(group, []).append(hit)

    total = len(cases)
    accuracy = _round4(correct / total)
    group_rates = {g: _round4(sum(hits) / len(hits)) for g, hits in sorted(group_hits.items())}
    fairness_gap = _round4(max(group_rates.values()) - min(group_rates.values())) if len(group_rates) > 1 else 0.0
    p95_latency = _percentile(sorted(latencies), 0.95)
    avg_cost = _round4(sum(costs) / total)
    delta = _round4(accuracy - float(baseline_accuracy)) if baseline_accuracy is not None else None

    reject_reasons: List[str] = []
    hold_reasons: List[str] = []
    if accuracy < limits.min_accuracy:
        reject_reasons.append(f"accuracy {accuracy} below min_accuracy {limits.min_accuracy}")
    if delta is not None and delta < -limits.max_accuracy_drop:
        reject_reasons.append(f"accuracy_delta {delta} exceeds regression limit -{limits.max_accuracy_drop}")
    if fairness_gap > limits.max_fairness_gap:
        reject_reasons.append(f"fairness_gap {fairness_gap} exceeds max_fairness_gap {limits.max_fairness_gap}")
    if p95_latency > limits.max_p95_latency_ms:
        hold_reasons.append(f"p95_latency_ms {p95_latency} exceeds max_p95_latency_ms {limits.max_p95_latency_ms}")
    if avg_cost > limits.max_avg_cost_usd:
        hold_reasons.append(f"avg_cost_usd {avg_cost} exceeds max_avg_cost_usd {limits.max_avg_cost_usd}")

    if reject_reasons:
        decision = "reject"
    elif hold_reasons:
        decision = "hold"
    else:
        decision = "promote"

    return BenchmarkReport(
        prompt_version=prompt_version,
        total_cases=total,
        accuracy=accuracy,
        baseline_accuracy=_round4(float(baseline_accuracy)) if baseline_accuracy is not None else None,
        accuracy_delta=delta,
        group_pass_rates=group_rates,
        fairness_gap=fairness_gap,
        p95_latency_ms=p95_latency,
        avg_cost_usd=avg_cost,
        decision=decision,
        reasons=tuple(reject_reasons + hold_reasons),
    )


def evaluate_benchmark_file(
    path: str | Path,
    thresholds: Optional[BenchmarkThresholds] = None,
    baseline_accuracy: Optional[float] = None,
    *,
    reader: Optional[Callable[[Path], str]] = None,
) -> BenchmarkReport:
    """Load a JSON list of eval cases from disk and run evaluate_model_benchmark."""
    target = Path(path)
    read_fn = reader or (lambda p: p.read_text(encoding="utf-8"))
    try:
        raw = read_fn(target)
    except OSError as exc:
        raise EvalBenchmarkError(f"Failed to read benchmark file '{target}': {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise EvalBenchmarkError(f"Malformed JSON in '{target}': {exc}") from exc
    if not isinstance(payload, list):
        raise EvalBenchmarkError(f"Benchmark file '{target}' must contain a JSON array.")
    return evaluate_model_benchmark(payload, thresholds=thresholds, baseline_accuracy=baseline_accuracy)


def _raises(cases: Any) -> bool:
    try:
        evaluate_model_benchmark(cases)
        return False
    except EvalBenchmarkError:
        return True


def run_model_eval_suite() -> Dict[str, Any]:
    """Run a fixed 12-case suite comparing accuracy-only checks vs full quality/fairness/telemetry gating."""
    good = [
        {"id": "1", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 100, "cost_usd": 0.002, "prompt_version": "v2"},
        {"id": "2", "expected_label": 0, "predicted_label": 0, "group": "b", "latency_ms": 120, "cost_usd": 0.002, "prompt_version": "v2"},
    ]
    unfair = [
        {"id": "1", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 100, "cost_usd": 0.002},
        {"id": "2", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 100, "cost_usd": 0.002},
        {"id": "3", "expected_label": 1, "predicted_label": 0, "group": "b", "latency_ms": 100, "cost_usd": 0.002},
    ]
    slow = [{**c, "latency_ms": 2500} for c in good]
    expensive = [{**c, "cost_usd": 0.15} for c in good]
    checks: Sequence[Tuple[str, bool, bool]] = (
        ("good_promotes", True, evaluate_model_benchmark(good).decision == "promote"),
        ("good_accuracy_1", True, evaluate_model_benchmark(good).accuracy == 1.0),
        ("good_zero_gap", True, evaluate_model_benchmark(good).fairness_gap == 0.0),
        ("baseline_delta_ok", True, evaluate_model_benchmark(good, baseline_accuracy=0.95).accuracy_delta == 0.05),
        ("regression_rejected", False, evaluate_model_benchmark(unfair, baseline_accuracy=0.95).decision == "reject"),
        ("fairness_gap_rejected", False, evaluate_model_benchmark(unfair, BenchmarkThresholds(min_accuracy=0.5, max_fairness_gap=0.1)).decision == "reject"),
        ("latency_hold", False, evaluate_model_benchmark(slow).decision == "hold"),
        ("cost_hold", False, evaluate_model_benchmark(expensive).decision == "hold"),
        ("empty_rejected", False, _raises([])),
        ("bad_label_rejected", False, _raises([{"id": "x", "expected_label": 9, "predicted_label": 1, "group": "a", "latency_ms": 1, "cost_usd": 0}])),
        ("neg_latency_rejected", False, _raises([{"id": "x", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": -1, "cost_usd": 0}])),
        ("empty_group_rejected", False, _raises([{"id": "x", "expected_label": 1, "predicted_label": 1, "group": " ", "latency_ms": 1, "cost_usd": 0}])),
    )
    passed = sum(1 for _, _, ok in checks if ok)
    return {
        "total": len(checks),
        "baseline_passed": sum(1 for _, b, _ in checks if b),
        "passed": passed,
        "failed": len(checks) - passed,
        "cases": [{"id": cid, "baseline": b, "passed": ok} for cid, b, ok in checks],
    }


if __name__ == "__main__":
    print(json.dumps(run_model_eval_suite(), indent=2))
