import math
import pytest

from surface_karya import (
    EVAL_WORKFLOW_CASES,
    ToolCallTrace,
    ToolSchemaSpec,
    ToolWorkflowEvaluator,
    WorkflowEvalCase,
    WorkflowEvalError,
    evaluate_tool_workflow,
    run_tool_workflow_eval,
)


def _schemas() -> tuple[ToolSchemaSpec, ...]:
    return (
        ToolSchemaSpec("search_docs", required_args=("query",), max_latency_ms=250.0),
        ToolSchemaSpec("summarize_section", required_args=("doc_id", "style"), max_latency_ms=400.0),
        ToolSchemaSpec("create_task", required_args=("title", "assignee"), max_latency_ms=300.0),
    )


def test_normal_valid_tool_workflow_and_benchmark() -> None:
    evaluator = ToolWorkflowEvaluator(_schemas(), workflow_max_latency_ms=1000.0)
    traces = (
        ToolCallTrace("search_docs", {"query": "q3 launch risks"}, 110.0, True),
        ToolCallTrace("summarize_section", {"doc_id": "d-42", "style": "bullet"}, 240.0, True),
        ToolCallTrace("create_task", {"title": "Review risks", "assignee": "eng"}, 95.0, True),
    )
    report = evaluator.evaluate(
        "wf-copilot-01",
        traces,
        expected_sequence=("search_docs", "summarize_section", "create_task"),
    )
    assert report.passed is True
    assert report.total_latency_ms == pytest.approx(445.0)
    assert report.tool_accuracy == pytest.approx(1.0)
    assert report.violations == ()

    baseline_pass, eval_pass, summary = run_tool_workflow_eval(EVAL_WORKFLOW_CASES)
    assert len(EVAL_WORKFLOW_CASES) == 12
    assert baseline_pass == 0
    assert eval_pass == 12
    assert summary.case_count == 12
    assert summary.pass_rate == pytest.approx(1.0)


def test_empty_workflow_raises() -> None:
    evaluator = ToolWorkflowEvaluator(_schemas())
    with pytest.raises(WorkflowEvalError, match="workflow_id"):
        evaluator.evaluate("", (ToolCallTrace("search_docs", {"query": "x"}, 10.0, True),))
    with pytest.raises(WorkflowEvalError, match="traces"):
        evaluator.evaluate("wf-empty", ())


def test_malformed_trace_rejected() -> None:
    with pytest.raises(WorkflowEvalError, match="latency_ms"):
        evaluate_tool_workflow(
            "wf-neg-latency",
            (ToolCallTrace("search_docs", {"query": "x"}, -1.0, True),),
            _schemas(),
        )
    with pytest.raises(WorkflowEvalError, match="tool_name"):
        evaluate_tool_workflow(
            "wf-blank-tool",
            (ToolCallTrace("  ", {"query": "x"}, 12.0, True),),
            _schemas(),
        )
    with pytest.raises(WorkflowEvalError, match="arguments"):
        evaluate_tool_workflow(
            "wf-bad-args",
            (ToolCallTrace("search_docs", ["not-a-dict"], 12.0, True),),  # type: ignore[arg-type]
            _schemas(),
        )


def test_latency_boundary() -> None:
    evaluator = ToolWorkflowEvaluator(_schemas(), workflow_max_latency_ms=500.0)
    exact = (
        ToolCallTrace("search_docs", {"query": "slo"}, 250.0, True),
        ToolCallTrace("summarize_section", {"doc_id": "d-1", "style": "concise"}, 250.0, True),
    )
    over = (
        ToolCallTrace("search_docs", {"query": "slo"}, 250.0, True),
        ToolCallTrace("summarize_section", {"doc_id": "d-1", "style": "concise"}, 250.01, True),
    )
    assert evaluator.evaluate("wf-exact", exact, ("search_docs", "summarize_section")).passed is True
    over_report = evaluator.evaluate("wf-over", over, ("search_docs", "summarize_section"))
    assert over_report.passed is False
    assert "workflow_latency_exceeded" in over_report.violations


def test_telemetry_sink_failure_wrapped() -> None:
    def failing_sink(_payload: dict) -> None:
        raise TimeoutError("telemetry collector timed out")

    evaluator = ToolWorkflowEvaluator(_schemas(), telemetry_sink=failing_sink)
    with pytest.raises(WorkflowEvalError, match="telemetry sink failed"):
        evaluator.evaluate(
            "wf-sink",
            (ToolCallTrace("search_docs", {"query": "ok"}, 45.0, True),),
        )


def test_instrumentation_invariants_and_determinism() -> None:
    _, _, first = run_tool_workflow_eval(EVAL_WORKFLOW_CASES)
    _, _, second = run_tool_workflow_eval(EVAL_WORKFLOW_CASES)
    assert 0.0 <= first.pass_rate <= 1.0
    assert first.p95_latency_ms >= first.mean_latency_ms >= 0.0
    assert math.isfinite(first.p95_latency_ms)
    assert first == second
    assert isinstance(EVAL_WORKFLOW_CASES[0], WorkflowEvalCase)
