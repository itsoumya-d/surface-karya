"""Tests for automated model quality, regression, fairness, and telemetry benchmarking."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from surface_karya.model_eval_benchmark import (
    BenchmarkThresholds,
    EvalBenchmarkError,
    evaluate_benchmark_file,
    evaluate_model_benchmark,
    run_model_eval_suite,
)


def _balanced_cases() -> list[dict]:
    return [
        {"id": "c1", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 120.0, "cost_usd": 0.002, "prompt_version": "v2"},
        {"id": "c2", "expected_label": 0, "predicted_label": 0, "group": "a", "latency_ms": 140.0, "cost_usd": 0.002, "prompt_version": "v2"},
        {"id": "c3", "expected_label": 1, "predicted_label": 1, "group": "b", "latency_ms": 110.0, "cost_usd": 0.003, "prompt_version": "v2"},
        {"id": "c4", "expected_label": 0, "predicted_label": 0, "group": "b", "latency_ms": 160.0, "cost_usd": 0.003, "prompt_version": "v2"},
    ]


def test_normal_case_promotes_balanced_low_latency_candidate() -> None:
    report = evaluate_model_benchmark(_balanced_cases(), baseline_accuracy=0.80)
    assert report.decision == "promote"
    assert report.accuracy == 1.0
    assert report.accuracy_delta == 0.2
    assert report.fairness_gap == 0.0
    assert report.p95_latency_ms <= 200.0
    assert report.reasons == ()


def test_empty_input_raises_typed_error() -> None:
    with pytest.raises(EvalBenchmarkError, match="non-empty"):
        evaluate_model_benchmark([])


def test_malformed_input_raises_typed_error() -> None:
    with pytest.raises(EvalBenchmarkError, match="binary"):
        evaluate_model_benchmark([{"id": "x", "expected_label": 2, "predicted_label": 1, "group": "a", "latency_ms": 10.0, "cost_usd": 0.001}])
    with pytest.raises(EvalBenchmarkError, match="latency_ms"):
        evaluate_model_benchmark([{"id": "x", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": -5.0, "cost_usd": 0.001}])
    with pytest.raises(EvalBenchmarkError, match="group"):
        evaluate_model_benchmark([{"id": "x", "expected_label": 1, "predicted_label": 1, "group": "  ", "latency_ms": 10.0, "cost_usd": 0.001}])


def test_regression_and_fairness_and_latency_gates_reject_or_hold() -> None:
    unfair = [
        {"id": "1", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 100.0, "cost_usd": 0.002},
        {"id": "2", "expected_label": 1, "predicted_label": 1, "group": "a", "latency_ms": 100.0, "cost_usd": 0.002},
        {"id": "3", "expected_label": 1, "predicted_label": 0, "group": "b", "latency_ms": 100.0, "cost_usd": 0.002},
        {"id": "4", "expected_label": 1, "predicted_label": 0, "group": "b", "latency_ms": 100.0, "cost_usd": 0.002},
    ]
    r_fair = evaluate_model_benchmark(unfair, BenchmarkThresholds(min_accuracy=0.5, max_fairness_gap=0.15))
    assert r_fair.decision == "reject"
    assert r_fair.fairness_gap == 1.0
    assert any("fairness_gap" in msg for msg in r_fair.reasons)

    r_reg = evaluate_model_benchmark(_balanced_cases(), BenchmarkThresholds(min_accuracy=0.7, max_accuracy_drop=0.05), baseline_accuracy=1.0)
    assert r_reg.decision == "promote"

    slow = [{**c, "latency_ms": 900.0} for c in _balanced_cases()]
    r_slow = evaluate_model_benchmark(slow, BenchmarkThresholds(max_p95_latency_ms=500.0))
    assert r_slow.decision == "hold"
    assert any("p95_latency_ms" in msg for msg in r_slow.reasons)


def test_boundary_values_and_file_failures(tmp_path: Path) -> None:
    report = evaluate_model_benchmark([{"id": "only", "expected_label": 0, "predicted_label": 0, "group": "g", "latency_ms": 0.0, "cost_usd": 0.0}])
    assert report.accuracy == 1.0
    assert report.fairness_gap == 0.0

    with pytest.raises(EvalBenchmarkError, match="Failed to read"):
        evaluate_benchmark_file(tmp_path / "missing.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{bad-json", encoding="utf-8")
    with pytest.raises(EvalBenchmarkError, match="Malformed JSON"):
        evaluate_benchmark_file(bad)
    def timeout_reader(_: Path) -> str:
        raise OSError("reader timed out")
    with pytest.raises(EvalBenchmarkError, match="timed out"):
        evaluate_benchmark_file(bad, reader=timeout_reader)
    good = tmp_path / "ok.json"
    good.write_text(json.dumps(_balanced_cases()), encoding="utf-8")
    assert evaluate_benchmark_file(good).decision == "promote"


def test_invariant_permutation_invariance_of_metrics() -> None:
    cases = _balanced_cases()
    rev = list(reversed(cases))
    r1 = evaluate_model_benchmark(cases, baseline_accuracy=0.9)
    r2 = evaluate_model_benchmark(rev, baseline_accuracy=0.9)
    assert r1.accuracy == r2.accuracy
    assert r1.fairness_gap == r2.fairness_gap
    assert r1.p95_latency_ms == r2.p95_latency_ms
    assert r1.avg_cost_usd == r2.avg_cost_usd
    assert r1.decision == r2.decision


def test_fixed_12_case_eval_suite_reaches_12_of_12() -> None:
    summary = run_model_eval_suite()
    assert summary["total"] == 12
    assert summary["baseline_passed"] == 4
    assert summary["passed"] == 12
    assert summary["failed"] == 0
