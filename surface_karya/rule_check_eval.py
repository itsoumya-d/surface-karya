"""Declarative jurisdiction rule-pack and extraction confidence evaluator."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
from typing import Any, Callable, Mapping, Sequence

VALID_OPERATORS = frozenset({"lte", "gte", "eq", "in", "non_empty"})


class RuleEvaluationError(ValueError):
    """Raised on invalid rule-pack configuration, malformed submission, or audit failure."""


class ReviewOutcome(str, Enum):
    """Decision state produced for a checked product submission."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


@dataclass(frozen=True)
class RuleSpec:
    rule_id: str
    jurisdiction: str
    field: str
    operator: str
    threshold: Any
    source_ref: str
    review_margin: float = 0.0
    min_confidence: float = 0.75


@dataclass(frozen=True)
class SubmissionRecord:
    submission_id: str
    jurisdiction: str
    fields: Mapping[str, Any]
    confidences: Mapping[str, float]


@dataclass(frozen=True)
class RuleCitation:
    rule_id: str
    field: str
    source_ref: str
    observed: Any
    confidence: float
    outcome: ReviewOutcome
    detail: str


@dataclass(frozen=True)
class RuleCheckResult:
    submission_id: str
    jurisdiction: str
    decision: ReviewOutcome
    citations: tuple[RuleCitation, ...]
    violations: tuple[str, ...]
    review_reasons: tuple[str, ...]


@dataclass(frozen=True)
class RuleEvalCase:
    case_id: str
    submission: SubmissionRecord
    expected_decision: ReviewOutcome


@dataclass(frozen=True)
class RuleEvalSummary:
    case_count: int
    matched_cases: int
    baseline_matched: int
    evaluated_accuracy: float
    baseline_accuracy: float
    approved: int
    rejected: int
    needs_review: int
    cited_rule_count: int


DEFAULT_RULE_PACK: tuple[RuleSpec, ...] = (
    RuleSpec("us-ca-cov", "US-CA", "lot_coverage_pct", "lte", 45.0, "code:CA-RES-4.2", review_margin=1.5),
    RuleSpec("us-ca-hgt", "US-CA", "height_m", "lte", 10.5, "code:CA-RES-4.5", review_margin=0.4),
    RuleSpec("us-ca-zone", "US-CA", "zone_code", "in", ("R1", "R2", "MU1"), "code:CA-ZONING-2.1"),
    RuleSpec("au-nsw-cov", "AU-NSW", "lot_coverage_pct", "lte", 50.0, "code:NSW-SEPP-3.1", review_margin=1.5),
    RuleSpec("au-nsw-set", "AU-NSW", "front_setback_m", "gte", 4.5, "code:NSW-SEPP-3.4", review_margin=0.25),
    RuleSpec("nz-akl-hgt", "NZ-AKL", "height_m", "lte", 9.0, "code:AKL-AUP-H4", review_margin=0.3),
)

EVAL_RULE_CASES: tuple[RuleEvalCase, ...] = (
    RuleEvalCase("rc-01-clean-pass", SubmissionRecord("s1", "US-CA", {"lot_coverage_pct": 36.0, "height_m": 8.0, "zone_code": "R1"}, {"lot_coverage_pct": 0.94, "height_m": 0.93, "zone_code": 0.96}), ReviewOutcome.APPROVED),
    RuleEvalCase("rc-02-low-conf-cov", SubmissionRecord("s2", "US-CA", {"lot_coverage_pct": 39.0, "height_m": 8.0, "zone_code": "R1"}, {"lot_coverage_pct": 0.58, "height_m": 0.92, "zone_code": 0.95}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-03-near-cov-margin", SubmissionRecord("s3", "US-CA", {"lot_coverage_pct": 44.2, "height_m": 8.0, "zone_code": "R1"}, {"lot_coverage_pct": 0.91, "height_m": 0.91, "zone_code": 0.91}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-04-near-hgt-margin", SubmissionRecord("s4", "US-CA", {"lot_coverage_pct": 32.0, "height_m": 10.3, "zone_code": "R2"}, {"lot_coverage_pct": 0.92, "height_m": 0.89, "zone_code": 0.95}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-05-over-coverage", SubmissionRecord("s5", "US-CA", {"lot_coverage_pct": 46.5, "height_m": 8.0, "zone_code": "R1"}, {"lot_coverage_pct": 0.96, "height_m": 0.94, "zone_code": 0.96}), ReviewOutcome.REJECTED),
    RuleEvalCase("rc-06-invalid-zone", SubmissionRecord("s6", "US-CA", {"lot_coverage_pct": 30.0, "height_m": 7.5, "zone_code": "IND2"}, {"lot_coverage_pct": 0.95, "height_m": 0.95, "zone_code": 0.97}), ReviewOutcome.REJECTED),
    RuleEvalCase("rc-07-missing-field-conf", SubmissionRecord("s7", "AU-NSW", {"lot_coverage_pct": 42.0, "front_setback_m": 5.0}, {"lot_coverage_pct": 0.91}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-08-nsw-near-setback", SubmissionRecord("s8", "AU-NSW", {"lot_coverage_pct": 40.0, "front_setback_m": 4.6}, {"lot_coverage_pct": 0.93, "front_setback_m": 0.92}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-09-nsw-clean-pass", SubmissionRecord("s9", "AU-NSW", {"lot_coverage_pct": 40.0, "front_setback_m": 5.2}, {"lot_coverage_pct": 0.94, "front_setback_m": 0.93}), ReviewOutcome.APPROVED),
    RuleEvalCase("rc-10-nsw-setback-fail", SubmissionRecord("s10", "AU-NSW", {"lot_coverage_pct": 41.0, "front_setback_m": 3.8}, {"lot_coverage_pct": 0.95, "front_setback_m": 0.95}), ReviewOutcome.REJECTED),
    RuleEvalCase("rc-11-nz-low-conf-hgt", SubmissionRecord("s11", "NZ-AKL", {"height_m": 7.9}, {"height_m": 0.62}), ReviewOutcome.NEEDS_REVIEW),
    RuleEvalCase("rc-12-nz-clean-pass", SubmissionRecord("s12", "NZ-AKL", {"height_m": 7.9}, {"height_m": 0.95}), ReviewOutcome.APPROVED),
)


def _as_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuleEvaluationError(f"{label} must be a finite number")
    num = float(value)
    if not math.isfinite(num):
        raise RuleEvaluationError(f"{label} must be finite")
    return num


def _validate_rule(rule: RuleSpec) -> None:
    if not rule.rule_id.strip() or not rule.jurisdiction.strip() or not rule.field.strip():
        raise RuleEvaluationError("rule_id, jurisdiction, and field must be non-empty")
    if rule.operator not in VALID_OPERATORS:
        raise RuleEvaluationError(f"Unsupported operator '{rule.operator}' in rule {rule.rule_id}")
    if not rule.source_ref.strip():
        raise RuleEvaluationError(f"source_ref must be non-empty for rule {rule.rule_id}")
    if rule.review_margin < 0.0 or not math.isfinite(rule.review_margin):
        raise RuleEvaluationError(f"review_margin must be finite >= 0 for {rule.rule_id}")
    if not 0.0 <= rule.min_confidence <= 1.0 or not math.isfinite(rule.min_confidence):
        raise RuleEvaluationError(f"min_confidence must stay in [0.0, 1.0] for {rule.rule_id}")
    if rule.operator in ("lte", "gte"):
        _as_finite_float(rule.threshold, f"threshold for {rule.rule_id}")


class RuleCheckEvaluator:
    """Evaluates extracted submission fields against jurisdiction rule packs and confidence gates."""

    def __init__(
        self,
        rules: Sequence[RuleSpec],
        audit_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if not rules:
            raise RuleEvaluationError("rules must be non-empty")
        by_jurisdiction: dict[str, list[RuleSpec]] = {}
        for rule in rules:
            _validate_rule(rule)
            by_jurisdiction.setdefault(rule.jurisdiction, []).append(rule)
        self._rules_by_jurisdiction = {k: tuple(v) for k, v in by_jurisdiction.items()}
        self._audit_sink = audit_sink

    def evaluate(self, submission: SubmissionRecord) -> RuleCheckResult:
        if not isinstance(submission.submission_id, str) or not submission.submission_id.strip():
            raise RuleEvaluationError("submission_id must be a non-empty string")
        if not submission.fields:
            raise RuleEvaluationError("fields must be non-empty")
        rules = self._rules_by_jurisdiction.get(submission.jurisdiction)
        if not rules:
            raise RuleEvaluationError(f"Unknown jurisdiction rule pack: {submission.jurisdiction}")

        citations: list[RuleCitation] = []
        violations: list[str] = []
        review_reasons: list[str] = []

        for rule in rules:
            if rule.field not in submission.fields:
                reason = f"missing_field:{rule.rule_id}:{rule.field}"
                review_reasons.append(reason)
                citations.append(RuleCitation(rule.rule_id, rule.field, rule.source_ref, None, 0.0, ReviewOutcome.NEEDS_REVIEW, reason))
                continue

            raw_val = submission.fields[rule.field]
            conf = _as_finite_float(submission.confidences.get(rule.field, 0.0), f"confidence[{rule.field}]")
            if not 0.0 <= conf <= 1.0:
                raise RuleEvaluationError(f"confidence[{rule.field}] must stay in [0.0, 1.0]")

            passed, near_boundary, detail = _check_rule_value(rule, raw_val)
            if not passed:
                violations.append(detail)
                outcome = ReviewOutcome.REJECTED
            elif conf < rule.min_confidence:
                reason = f"low_confidence:{rule.rule_id}:{conf:.2f}<{rule.min_confidence:.2f}"
                review_reasons.append(reason)
                outcome, detail = ReviewOutcome.NEEDS_REVIEW, reason
            elif near_boundary:
                reason = f"near_boundary:{rule.rule_id}:{detail}"
                review_reasons.append(reason)
                outcome, detail = ReviewOutcome.NEEDS_REVIEW, reason
            else:
                outcome = ReviewOutcome.APPROVED

            citations.append(RuleCitation(rule.rule_id, rule.field, rule.source_ref, raw_val, conf, outcome, detail))

        decision = ReviewOutcome.REJECTED if violations else (ReviewOutcome.NEEDS_REVIEW if review_reasons else ReviewOutcome.APPROVED)
        result = RuleCheckResult(submission.submission_id, submission.jurisdiction, decision, tuple(citations), tuple(violations), tuple(review_reasons))
        if self._audit_sink is not None:
            try:
                self._audit_sink({"submission_id": result.submission_id, "jurisdiction": result.jurisdiction, "decision": result.decision.value, "citation_count": len(result.citations)})
            except Exception as exc:
                raise RuleEvaluationError(f"audit sink failed: {exc}") from exc
        return result


def _check_rule_value(rule: RuleSpec, observed: Any) -> tuple[bool, bool, str]:
    op = rule.operator
    if op in ("lte", "gte"):
        val, limit = _as_finite_float(observed, f"field[{rule.field}]"), float(rule.threshold)
        passed = val <= limit if op == "lte" else val >= limit
        near = passed and rule.review_margin > 0.0 and abs(limit - val) <= rule.review_margin
        return passed, near, f"{rule.field}={val} {op} {limit}"
    if op == "eq":
        return observed == rule.threshold, False, f"{rule.field}=={rule.threshold}"
    if op == "in":
        return observed in rule.threshold, False, f"{rule.field} in {rule.threshold}"
    return (isinstance(observed, str) and bool(observed.strip())), False, f"{rule.field} non_empty"


def evaluate_submission(submission: SubmissionRecord, rules: Sequence[RuleSpec] = DEFAULT_RULE_PACK) -> RuleCheckResult:
    """Evaluate a single submission against a declarative rule pack."""
    return RuleCheckEvaluator(rules).evaluate(submission)


def _naive_baseline_decision(submission: SubmissionRecord, rules: Sequence[RuleSpec]) -> ReviewOutcome:
    for rule in rules:
        if rule.jurisdiction == submission.jurisdiction and rule.field in submission.fields:
            if not _check_rule_value(rule, submission.fields[rule.field])[0]:
                return ReviewOutcome.REJECTED
    return ReviewOutcome.APPROVED


def run_rule_eval_suite(cases: Sequence[RuleEvalCase] = EVAL_RULE_CASES, rules: Sequence[RuleSpec] = DEFAULT_RULE_PACK) -> RuleEvalSummary:
    """Benchmark RuleCheckEvaluator against un-gated baseline pass/reject checks."""
    if not cases:
        raise RuleEvaluationError("cases must be non-empty")
    evaluator = RuleCheckEvaluator(rules)
    matched = baseline_matched = approved = rejected = needs_review = cited = 0
    for case in cases:
        res = evaluator.evaluate(case.submission)
        cited += sum(1 for c in res.citations if c.source_ref)
        matched += int(res.decision == case.expected_decision)
        baseline_matched += int(_naive_baseline_decision(case.submission, rules) == case.expected_decision)
        approved += int(res.decision == ReviewOutcome.APPROVED)
        rejected += int(res.decision == ReviewOutcome.REJECTED)
        needs_review += int(res.decision == ReviewOutcome.NEEDS_REVIEW)
    n = len(cases)
    return RuleEvalSummary(n, matched, baseline_matched, round(matched / n, 4), round(baseline_matched / n, 4), approved, rejected, needs_review, cited)
