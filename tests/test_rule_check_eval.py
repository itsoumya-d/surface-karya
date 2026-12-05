"""Tests for declarative jurisdiction rule-pack and extraction confidence evaluator."""

from __future__ import annotations

import math

import pytest

from surface_karya.rule_check_eval import (
    DEFAULT_RULE_PACK,
    EVAL_RULE_CASES,
    ReviewOutcome,
    RuleCheckEvaluator,
    RuleEvaluationError,
    RuleSpec,
    SubmissionRecord,
    evaluate_submission,
    run_rule_eval_suite,
)

_BASE_FIELDS = {"lot_coverage_pct": 38.0, "height_m": 8.5, "zone_code": "R1"}
_BASE_CONF = {"lot_coverage_pct": 0.95, "height_m": 0.92, "zone_code": 0.97}


def test_rule_check_normal_case() -> None:
    sub = SubmissionRecord("sub-normal-1", "US-CA", _BASE_FIELDS, _BASE_CONF)
    res = evaluate_submission(sub, DEFAULT_RULE_PACK)
    assert res.decision == ReviewOutcome.APPROVED
    assert res.violations == () and res.review_reasons == ()
    assert len(res.citations) == 3 and all(c.source_ref for c in res.citations)


def test_rule_check_empty_input() -> None:
    with pytest.raises(RuleEvaluationError, match="rules"):
        RuleCheckEvaluator(())
    evaluator = RuleCheckEvaluator(DEFAULT_RULE_PACK)
    with pytest.raises(RuleEvaluationError, match="submission_id"):
        evaluator.evaluate(SubmissionRecord("  ", "US-CA", {"height_m": 7.0}, {"height_m": 0.9}))
    with pytest.raises(RuleEvaluationError, match="fields"):
        evaluator.evaluate(SubmissionRecord("sub-empty", "US-CA", {}, {}))


def test_rule_check_malformed_input() -> None:
    evaluator = RuleCheckEvaluator(DEFAULT_RULE_PACK)
    with pytest.raises(RuleEvaluationError, match="operator"):
        RuleCheckEvaluator((RuleSpec("r-bad", "US-CA", "height_m", "regex", 10.0, "sec-1"),))
    with pytest.raises(RuleEvaluationError, match="finite"):
        evaluator.evaluate(SubmissionRecord("sub-nan", "US-CA", {**_BASE_FIELDS, "lot_coverage_pct": math.nan}, _BASE_CONF))
    with pytest.raises(RuleEvaluationError, match="confidence"):
        evaluator.evaluate(SubmissionRecord("sub-conf", "US-CA", _BASE_FIELDS, {**_BASE_CONF, "lot_coverage_pct": 1.4}))


def test_rule_check_boundary_value() -> None:
    evaluator = RuleCheckEvaluator(DEFAULT_RULE_PACK)
    edge_res = evaluator.evaluate(SubmissionRecord("sub-edge", "US-CA", {**_BASE_FIELDS, "lot_coverage_pct": 44.5}, _BASE_CONF))
    assert edge_res.decision == ReviewOutcome.NEEDS_REVIEW
    assert any("near_boundary" in r for r in edge_res.review_reasons)
    fail_res = evaluator.evaluate(SubmissionRecord("sub-fail", "US-CA", {**_BASE_FIELDS, "lot_coverage_pct": 45.1}, _BASE_CONF))
    assert fail_res.decision == ReviewOutcome.REJECTED and len(fail_res.violations) == 1


def test_rule_check_dependency_failure() -> None:
    evaluator = RuleCheckEvaluator(DEFAULT_RULE_PACK)
    with pytest.raises(RuleEvaluationError, match="jurisdiction"):
        evaluator.evaluate(SubmissionRecord("sub-uk", "XX-UNKNOWN", {"height_m": 6.0}, {"height_m": 0.9}))

    def broken_sink(_payload: dict) -> None:
        raise OSError("audit disk full")

    sink_eval = RuleCheckEvaluator(DEFAULT_RULE_PACK, audit_sink=broken_sink)
    with pytest.raises(RuleEvaluationError, match="audit sink"):
        sink_eval.evaluate(SubmissionRecord("sub-sink-1", "US-CA", _BASE_FIELDS, _BASE_CONF))


def test_rule_check_invariant_every_decision_cited_and_eval_suite() -> None:
    summary = run_rule_eval_suite(EVAL_RULE_CASES)
    assert summary.case_count == 12 and summary.matched_cases == 12
    assert summary.evaluated_accuracy == 1.0 and summary.evaluated_accuracy > summary.baseline_accuracy
    assert summary.approved + summary.rejected + summary.needs_review == summary.case_count
    assert summary.cited_rule_count > 0
