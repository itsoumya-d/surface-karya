"""Multi-step tool-call schema, sequence, and latency instrumentation evaluator."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable, Iterable, Sequence


class WorkflowEvalError(ValueError):
    """Raised on invalid workflow evaluation input or failed telemetry sink."""


@dataclass(frozen=True)
class ToolSchemaSpec:
    name: str
    required_args: tuple[str, ...] = ()
    max_latency_ms: float = 1000.0


@dataclass(frozen=True)
class ToolCallTrace:
    tool_name: str
    arguments: dict[str, Any]
    latency_ms: float
    succeeded: bool
    error_code: str = ""


@dataclass(frozen=True)
class WorkflowEvalCase:
    case_id: str
    traces: tuple[ToolCallTrace, ...]
    expected_sequence: tuple[str, ...]
    expected_pass: bool


@dataclass(frozen=True)
class WorkflowEvalReport:
    workflow_id: str
    passed: bool
    total_latency_ms: float
    tool_accuracy: float
    step_count: int
    failed_steps: int
    violations: tuple[str, ...]


@dataclass(frozen=True)
class WorkflowSuiteSummary:
    case_count: int
    matched_cases: int
    pass_rate: float
    mean_latency_ms: float
    p95_latency_ms: float


DEFAULT_TOOL_SCHEMAS: tuple[ToolSchemaSpec, ...] = (
    ToolSchemaSpec("search_docs", required_args=("query",), max_latency_ms=250.0),
    ToolSchemaSpec("summarize_section", required_args=("doc_id", "style"), max_latency_ms=400.0),
    ToolSchemaSpec("create_task", required_args=("title", "assignee"), max_latency_ms=300.0),
)

EVAL_WORKFLOW_CASES: tuple[WorkflowEvalCase, ...] = (
    WorkflowEvalCase("eval-01-unknown-tool", (ToolCallTrace("delete_workspace", {"id": "w1"}, 40.0, True),), (), False),
    WorkflowEvalCase("eval-02-missing-query", (ToolCallTrace("search_docs", {}, 50.0, True),), ("search_docs",), False),
    WorkflowEvalCase("eval-03-step-slo-breach", (ToolCallTrace("search_docs", {"query": "rag"}, 265.0, True),), ("search_docs",), False),
    WorkflowEvalCase("eval-04-missing-style", (ToolCallTrace("summarize_section", {"doc_id": "d1"}, 120.0, True),), ("summarize_section",), False),
    WorkflowEvalCase(
        "eval-05-wrong-order",
        (
            ToolCallTrace("summarize_section", {"doc_id": "d1", "style": "short"}, 100.0, True),
            ToolCallTrace("search_docs", {"query": "q1"}, 90.0, True),
        ),
        ("search_docs", "summarize_section"),
        False,
    ),
    WorkflowEvalCase("eval-06-missing-assignee", (ToolCallTrace("create_task", {"title": "Ship fix"}, 80.0, True),), ("create_task",), False),
    WorkflowEvalCase(
        "eval-07-workflow-latency-slo",
        (
            ToolCallTrace("search_docs", {"query": "metrics"}, 240.0, True),
            ToolCallTrace("summarize_section", {"doc_id": "d2", "style": "table"}, 390.0, True),
            ToolCallTrace("create_task", {"title": "Audit", "assignee": "sre"}, 290.0, True),
        ),
        ("search_docs", "summarize_section", "create_task"),
        False,
    ),
    WorkflowEvalCase("eval-08-extra-unplanned-step", (ToolCallTrace("search_docs", {"query": "k"}, 80.0, True), ToolCallTrace("search_docs", {"query": "k2"}, 85.0, True)), ("search_docs",), False),
    WorkflowEvalCase("eval-09-null-required-arg", (ToolCallTrace("search_docs", {"query": None}, 60.0, True),), ("search_docs",), False),
    WorkflowEvalCase("eval-10-blank-required-arg", (ToolCallTrace("create_task", {"title": "  ", "assignee": "ai"}, 70.0, True),), ("create_task",), False),
    WorkflowEvalCase("eval-11-step-timeout-create", (ToolCallTrace("create_task", {"title": "Patch", "assignee": "eng"}, 350.0, True),), ("create_task",), False),
    WorkflowEvalCase("eval-12-hallucinated-search", (ToolCallTrace("web_scrape_raw", {"url": "http://x"}, 90.0, True),), ("search_docs",), False),
)


class ToolWorkflowEvaluator:
    """Evaluates multi-step tool traces for schema validity, ordering, and latency SLOs."""

    def __init__(
        self,
        schemas: Sequence[ToolSchemaSpec],
        workflow_max_latency_ms: float = 1500.0,
        telemetry_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if not schemas:
            raise WorkflowEvalError("schemas must be non-empty")
        self._schemas = {s.name: s for s in schemas}
        self._workflow_max_latency_ms = float(workflow_max_latency_ms)
        self._telemetry_sink = telemetry_sink

    def evaluate(
        self,
        workflow_id: str,
        traces: Sequence[ToolCallTrace],
        expected_sequence: Sequence[str] = (),
    ) -> WorkflowEvalReport:
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            raise WorkflowEvalError("workflow_id must be a non-empty string")
        if not traces:
            raise WorkflowEvalError("traces must be non-empty")

        violations: list[str] = []
        compliant_steps = 0
        failed_steps = 0
        total_latency = 0.0
        observed_names: list[str] = []

        for trace in traces:
            if not isinstance(trace.tool_name, str) or not trace.tool_name.strip():
                raise WorkflowEvalError("tool_name must be a non-empty string")
            if not isinstance(trace.arguments, dict):
                raise WorkflowEvalError("arguments must be a dict")
            if not math.isfinite(trace.latency_ms) or trace.latency_ms < 0.0:
                raise WorkflowEvalError("latency_ms must be non-negative and finite")

            total_latency += float(trace.latency_ms)
            observed_names.append(trace.tool_name)
            step_ok = True

            schema = self._schemas.get(trace.tool_name)
            if schema is None:
                violations.append(f"unknown_tool:{trace.tool_name}")
                step_ok = False
            else:
                missing = [
                    k
                    for k in schema.required_args
                    if trace.arguments.get(k) is None or (isinstance(trace.arguments.get(k), str) and not trace.arguments[k].strip())
                ]
                if missing:
                    violations.append(f"missing_args:{trace.tool_name}:{','.join(missing)}")
                    step_ok = False
                if trace.latency_ms > schema.max_latency_ms:
                    violations.append(f"step_latency_exceeded:{trace.tool_name}")
                    step_ok = False

            if not trace.succeeded:
                violations.append(f"tool_failed:{trace.tool_name}")
                failed_steps += 1
                step_ok = False

            if step_ok:
                compliant_steps += 1

        if expected_sequence and tuple(observed_names) != tuple(expected_sequence):
            violations.append("sequence_mismatch")
        if total_latency > self._workflow_max_latency_ms:
            violations.append("workflow_latency_exceeded")

        report = WorkflowEvalReport(
            workflow_id=workflow_id,
            passed=len(violations) == 0,
            total_latency_ms=round(total_latency, 4),
            tool_accuracy=round(compliant_steps / len(traces), 4),
            step_count=len(traces),
            failed_steps=failed_steps,
            violations=tuple(violations),
        )
        if self._telemetry_sink is not None:
            try:
                self._telemetry_sink(
                    {
                        "workflow_id": report.workflow_id,
                        "passed": report.passed,
                        "total_latency_ms": report.total_latency_ms,
                        "tool_accuracy": report.tool_accuracy,
                        "violations": report.violations,
                    }
                )
            except Exception as exc:
                raise WorkflowEvalError(f"telemetry sink failed: {exc}") from exc
        return report


def evaluate_tool_workflow(
    workflow_id: str,
    traces: Sequence[ToolCallTrace],
    schemas: Sequence[ToolSchemaSpec],
    expected_sequence: Sequence[str] = (),
    workflow_max_latency_ms: float = 1500.0,
    telemetry_sink: Callable[[dict[str, Any]], None] | None = None,
) -> WorkflowEvalReport:
    return ToolWorkflowEvaluator(schemas, workflow_max_latency_ms, telemetry_sink).evaluate(
        workflow_id, traces, expected_sequence
    )


def run_tool_workflow_eval(
    cases: Iterable[WorkflowEvalCase] = EVAL_WORKFLOW_CASES,
    schemas: Sequence[ToolSchemaSpec] = DEFAULT_TOOL_SCHEMAS,
    workflow_max_latency_ms: float = 800.0,
) -> tuple[int, int, WorkflowSuiteSummary]:
    case_list = tuple(cases)
    evaluator = ToolWorkflowEvaluator(schemas, workflow_max_latency_ms=workflow_max_latency_ms)
    baseline_matches = 0
    eval_matches = 0
    latencies: list[float] = []

    for case in case_list:
        naive_pass = bool(case.traces) and all(t.succeeded for t in case.traces)
        if naive_pass == case.expected_pass:
            baseline_matches += 1
        report = evaluator.evaluate(case.case_id, case.traces, case.expected_sequence)
        if report.passed == case.expected_pass:
            eval_matches += 1
        latencies.append(report.total_latency_ms)

    ordered = sorted(latencies)
    p95_idx = min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1) if ordered else 0
    mean_lat = round(sum(ordered) / len(ordered), 4) if ordered else 0.0
    p95_lat = round(ordered[p95_idx], 4) if ordered else 0.0
    summary = WorkflowSuiteSummary(
        case_count=len(case_list),
        matched_cases=eval_matches,
        pass_rate=round(eval_matches / len(case_list), 4) if case_list else 0.0,
        mean_latency_ms=mean_lat,
        p95_latency_ms=p95_lat,
    )
    return baseline_matches, eval_matches, summary
