"""Requirement-to-contract readiness gate for production AI solution delivery."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence


class ContractGateError(ValueError):
    """Raised when contract clauses, telemetry inputs, or evidence loaders are invalid."""


@dataclass(frozen=True)
class ContractClause:
    """Single traceable client requirement mapped to quantitative runtime thresholds."""
    clause_id: str
    source_doc: str
    control_id: str
    description: str
    weight: int
    max_p95_ms: float
    max_error_rate: float
    min_grounding_rate: float


@dataclass(frozen=True)
class SolutionTelemetry:
    """Observed runtime and verification snapshot evaluated against contract clauses."""
    observed_p95_ms: float
    observed_error_rate: float
    observed_grounding_rate: float
    schema_valid: bool
    evidence_path: str


@dataclass(frozen=True)
class ClauseCheckResult:
    """Per-clause readiness outcome with source traceability and actionable remediation."""
    clause_id: str
    source_doc: str
    control_id: str
    passed: bool
    weight: int
    earned_weight: int
    reason: str
    next_action: str


@dataclass(frozen=True)
class ContractGateReport:
    """Aggregate readiness verdict with deterministic SHA-256 digest."""
    controls_checked: int
    controls_passed: int
    total_weight: int
    earned_weight: int
    passed: bool
    report_digest: str
    clause_results: List[ClauseCheckResult]


EvidenceLoaderFn = Callable[[Path], None]


def _default_evidence_loader(path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not payload:
        raise ValueError("evidence JSON must be a non-empty object")


def _validate_clause(clause: ContractClause) -> None:
    if not clause.clause_id.strip():
        raise ContractGateError("clause_id must be non-empty")
    if not clause.source_doc.strip():
        raise ContractGateError(f"clause '{clause.clause_id}' source_doc must be non-empty")
    if not clause.control_id.strip():
        raise ContractGateError(f"clause '{clause.clause_id}' control_id must be non-empty")
    if clause.weight <= 0 or clause.max_p95_ms <= 0:
        raise ContractGateError(f"clause '{clause.clause_id}' weight and max_p95_ms must be positive")
    if not (0.0 <= clause.max_error_rate <= 1.0) or not (0.0 <= clause.min_grounding_rate <= 1.0):
        raise ContractGateError(f"clause '{clause.clause_id}' rates must be in [0.0, 1.0]")


def _validate_telemetry(telemetry: SolutionTelemetry) -> None:
    if telemetry.observed_p95_ms < 0:
        raise ContractGateError("observed_p95_ms must be non-negative")
    if not (0.0 <= telemetry.observed_error_rate <= 1.0) or not (0.0 <= telemetry.observed_grounding_rate <= 1.0):
        raise ContractGateError("telemetry rates must be in [0.0, 1.0]")
    if not telemetry.evidence_path or not telemetry.evidence_path.strip():
        raise ContractGateError("evidence_path must be non-empty")


class SolutionContractGate:
    """Evaluates solution telemetry and on-disk evidence against client requirement clauses."""

    def __init__(self, evidence_loader: Optional[EvidenceLoaderFn] = None) -> None:
        loader = evidence_loader or _default_evidence_loader
        if not callable(loader):
            raise ContractGateError("evidence_loader must be callable")
        self._evidence_loader = loader

    def evaluate(self, clauses: Sequence[ContractClause], telemetry: SolutionTelemetry) -> ContractGateReport:
        """Check all 4 contract controls across requirement clauses and compute audit digest."""
        if not clauses:
            raise ContractGateError("clauses must contain at least one ContractClause")
        _validate_telemetry(telemetry)
        for clause in clauses:
            _validate_clause(clause)

        evidence_file = Path(telemetry.evidence_path)
        evidence_exists = evidence_file.is_file()
        if evidence_exists:
            try:
                self._evidence_loader(evidence_file)
            except Exception as exc:
                raise ContractGateError(f"Evidence validation failed for {evidence_file}: {exc}") from exc

        clause_results: List[ClauseCheckResult] = []
        latency_ok = error_ok = grounding_ok = True
        artifact_ok = evidence_exists and telemetry.schema_valid

        for clause in clauses:
            failures: List[str] = []
            actions: List[str] = []
            if telemetry.observed_p95_ms > clause.max_p95_ms:
                latency_ok = False
                failures.append(f"p95 latency {telemetry.observed_p95_ms}ms > {clause.max_p95_ms}ms")
                actions.append(f"Reduce p95 latency below {clause.max_p95_ms}ms")
            if telemetry.observed_error_rate > clause.max_error_rate:
                error_ok = False
                failures.append(f"error rate {telemetry.observed_error_rate} > {clause.max_error_rate}")
                actions.append(f"Lower error rate to <= {clause.max_error_rate}")
            if telemetry.observed_grounding_rate < clause.min_grounding_rate:
                grounding_ok = False
                failures.append(f"grounding rate {telemetry.observed_grounding_rate} < {clause.min_grounding_rate}")
                actions.append(f"Raise grounding rate to >= {clause.min_grounding_rate}")
            if not telemetry.schema_valid:
                failures.append("output schema check failed")
                actions.append("Run verify_output and fix schema defects")
            if not evidence_exists:
                failures.append(f"evidence file missing at {evidence_file}")
                actions.append(f"Write verified evidence JSON to {evidence_file}")

            passed = not failures
            clause_results.append(ClauseCheckResult(
                clause_id=clause.clause_id,
                source_doc=clause.source_doc,
                control_id=clause.control_id,
                passed=passed,
                weight=clause.weight,
                earned_weight=clause.weight if passed else 0,
                reason="All contract controls passed" if passed else "; ".join(failures),
                next_action="" if passed else "; ".join(actions),
            ))

        controls_passed = sum([latency_ok, error_ok, grounding_ok, artifact_ok])
        total_weight = sum(c.weight for c in clauses)
        earned_weight = sum(r.earned_weight for r in clause_results)
        digest_rows: List[Dict[str, object]] = [
            {"clause_id": r.clause_id, "control_id": r.control_id, "passed": r.passed, "earned_weight": r.earned_weight, "reason": r.reason}
            for r in clause_results
        ]
        report_digest = hashlib.sha256(json.dumps(digest_rows, sort_keys=True).encode("utf-8")).hexdigest()
        return ContractGateReport(
            controls_checked=4,
            controls_passed=controls_passed,
            total_weight=total_weight,
            earned_weight=earned_weight,
            passed=(controls_passed == 4 and earned_weight == total_weight),
            report_digest=report_digest,
            clause_results=clause_results,
        )


def evaluate_solution_contract(clauses: Sequence[ContractClause], telemetry: SolutionTelemetry) -> ContractGateReport:
    """Convenience helper evaluating clauses and telemetry with the default evidence loader."""
    return SolutionContractGate().evaluate(clauses, telemetry)
