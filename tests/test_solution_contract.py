"""Tests for requirement-to-contract readiness verification in surface_karya."""

from __future__ import annotations

from pathlib import Path
import pytest

from surface_karya import (
    ContractClause,
    ContractGateError,
    SolutionContractGate,
    SolutionTelemetry,
    evaluate_solution_contract,
)


def _make_evidence(tmp_path: Path, name: str = "evidence.json") -> Path:
    path = tmp_path / name
    path.write_text('{"status": "verified", "checks": 4}\n', encoding="utf-8")
    return path


def test_normal_case_all_controls_pass(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    clauses = [
        ContractClause("REQ-1", "sow-v1.md#L12", "LATENCY-SLA", "p95 <= 450ms", 50, 450.0, 0.02, 0.95),
        ContractClause("REQ-2", "sow-v1.md#L24", "GROUNDED-CITATIONS", "grounding >= 0.95", 50, 500.0, 0.05, 0.95),
    ]
    telemetry = SolutionTelemetry(320.0, 0.01, 0.98, True, str(evidence))
    report = evaluate_solution_contract(clauses, telemetry)
    assert report.passed is True
    assert report.controls_checked == 4
    assert report.controls_passed == 4
    assert report.earned_weight == 100
    assert report.total_weight == 100
    assert len(report.report_digest) == 64


def test_empty_clauses_raises_clear_error(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    telemetry = SolutionTelemetry(300.0, 0.01, 0.96, True, str(evidence))
    with pytest.raises(ContractGateError, match="at least one ContractClause"):
        evaluate_solution_contract([], telemetry)


def test_malformed_clause_raises_clear_error(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    telemetry = SolutionTelemetry(300.0, 0.01, 0.96, True, str(evidence))
    bad_clause = ContractClause("REQ-BAD", "   ", "CTL-1", "Invalid source", 10, 0.0, 0.05, 0.90)
    with pytest.raises(ContractGateError, match="source_doc must be non-empty"):
        evaluate_solution_contract([bad_clause], telemetry)


def test_boundary_values_exact_thresholds_pass_and_over_fails(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    clause = ContractClause("REQ-EDGE", "spec.md#L1", "EDGE-SLA", "Boundary check", 100, 500.0, 0.05, 0.90)
    pass_report = evaluate_solution_contract([clause], SolutionTelemetry(500.0, 0.05, 0.90, True, str(evidence)))
    assert pass_report.passed is True
    assert pass_report.controls_passed == 4

    fail_report = evaluate_solution_contract([clause], SolutionTelemetry(500.1, 0.05, 0.90, True, str(evidence)))
    assert fail_report.passed is False
    assert fail_report.earned_weight == 0
    assert "p95 latency" in fail_report.clause_results[0].reason
    assert fail_report.clause_results[0].next_action != ""


def test_missing_evidence_file_fails_with_actionable_next_step(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    clause = ContractClause("REQ-EV", "spec.md#L8", "ARTIFACT-CHECK", "Evidence on disk", 40, 500.0, 0.05, 0.90)
    report = evaluate_solution_contract([clause], SolutionTelemetry(200.0, 0.0, 1.0, True, str(missing)))
    assert report.passed is False
    assert report.controls_passed == 3
    assert "evidence file missing" in report.clause_results[0].reason.lower()
    assert "write" in report.clause_results[0].next_action.lower()


def test_dependency_timeout_raises_clear_error(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    clause = ContractClause("REQ-DEP", "spec.md#L10", "REMOTE-CHECK", "Validator", 30, 500.0, 0.05, 0.90)
    telemetry = SolutionTelemetry(200.0, 0.0, 1.0, True, str(evidence))

    def _timeout_loader(_path: Path) -> None:
        raise TimeoutError("evidence store timed out after 5s")

    gate = SolutionContractGate(evidence_loader=_timeout_loader)
    with pytest.raises(ContractGateError, match="Evidence validation failed.*timed out"):
        gate.evaluate([clause], telemetry)


def test_property_digest_deterministic_and_weights_bounded(tmp_path: Path) -> None:
    evidence = _make_evidence(tmp_path)
    clauses = [
        ContractClause("REQ-A", "a.md#L1", "CTL-A", "Check A", 35, 300.0, 0.02, 0.90),
        ContractClause("REQ-B", "b.md#L2", "CTL-B", "Check B", 65, 150.0, 0.01, 0.95),
    ]
    telemetry = SolutionTelemetry(200.0, 0.01, 0.96, True, str(evidence))
    r1 = evaluate_solution_contract(clauses, telemetry)
    r2 = evaluate_solution_contract(clauses, telemetry)
    assert r1.report_digest == r2.report_digest
    assert 0 <= r1.earned_weight <= r1.total_weight
    assert 0 <= r1.controls_passed <= r1.controls_checked == 4
    assert r1.clause_results[0].passed is True
    assert r1.clause_results[1].passed is False
    assert r1.earned_weight == 35
