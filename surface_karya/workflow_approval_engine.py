"""Internal AI workflow state, context grounding, and human-approval engine."""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

_SECRET_RE = re.compile(r"(?:api_?key|token|secret|password|authorization)=[^\s&]+", re.IGNORECASE)
VALID_STATES = frozenset({"completed", "awaiting_approval", "escalated", "failed"})


class WorkflowConfigError(ValueError):
    """Raised when a workflow plan or policy is empty or malformed."""


@dataclass(frozen=True)
class ContextDoc:
    doc_id: str
    content: str


@dataclass(frozen=True)
class WorkflowPolicy:
    allowed_tools: tuple[str, ...] = ("kb_lookup", "ticket_summary")
    approval_required_tools: tuple[str, ...] = ()
    max_context_chars: int = 2000
    required_output_keys: tuple[str, ...] = ("summary", "citations")
    min_citations: int = 1


@dataclass(frozen=True)
class WorkflowPlan:
    run_id: str
    tool: str
    docs: tuple[ContextDoc, ...] = ()
    require_human_approval: bool = False
    human_approved: bool = False


@dataclass(frozen=True)
class WorkflowRunOutcome:
    run_id: str
    state: str
    tool: str
    context_chars: int
    audit_digest: str
    approved_output: dict[str, object] | None = None
    error_code: str | None = None
    error_detail: str | None = None


@dataclass(frozen=True)
class ApprovalEvalSummary:
    total_cases: int
    before_correct: int
    after_correct: int
    before_accuracy: float
    after_accuracy: float
    elapsed_ms: float


def _redact(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


def _validate(plan: WorkflowPlan, policy: WorkflowPolicy) -> None:
    if not plan.run_id.strip():
        raise WorkflowConfigError("run_id must be non-empty")
    if not plan.tool.strip():
        raise WorkflowConfigError("tool must be non-empty")
    if not policy.allowed_tools or any(not t.strip() for t in policy.allowed_tools):
        raise WorkflowConfigError("allowed_tools must be non-empty")
    if policy.max_context_chars <= 0:
        raise WorkflowConfigError("max_context_chars must be positive")
    if policy.min_citations < 0:
        raise WorkflowConfigError("min_citations must be >= 0")


def _digest(run_id: str, tool: str, state: str, error_code: str | None, doc_ids: Sequence[str]) -> str:
    raw = json.dumps(
        {"run_id": run_id, "tool": tool, "state": state, "error_code": error_code, "docs": sorted(doc_ids)},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _result(
    plan: WorkflowPlan,
    state: str,
    context_chars: int,
    *,
    output: dict[str, object] | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
) -> WorkflowRunOutcome:
    doc_ids = [d.doc_id for d in plan.docs]
    return WorkflowRunOutcome(
        plan.run_id,
        state,
        plan.tool,
        context_chars,
        _digest(plan.run_id, plan.tool, state, error_code, doc_ids),
        output,
        error_code,
        error_detail,
    )


def execute_workflow_step(
    plan: WorkflowPlan,
    policy: WorkflowPolicy,
    runner: Callable[[str, str], Mapping[str, object]],
) -> WorkflowRunOutcome:
    """Execute one internal agent workflow step with context, tool, schema, and approval gates."""
    _validate(plan, policy)
    if plan.tool not in policy.allowed_tools:
        return _result(plan, "failed", 0, error_code="unapproved_tool")

    context_text = "\n".join(d.content for d in plan.docs)
    ctx_chars = len(context_text)
    if ctx_chars > policy.max_context_chars:
        return _result(plan, "escalated", ctx_chars, error_code="context_budget_exceeded")

    needs_approval = plan.require_human_approval or plan.tool in policy.approval_required_tools
    if needs_approval and not plan.human_approved:
        return _result(plan, "awaiting_approval", ctx_chars, error_code="human_approval_required")

    try:
        raw_out = runner(plan.tool, context_text)
    except Exception as exc:
        return _result(plan, "failed", ctx_chars, error_code="tool_error", error_detail=_redact(f"{type(exc).__name__}: {exc}"))

    if not isinstance(raw_out, Mapping):
        return _result(plan, "failed", ctx_chars, error_code="malformed_output")

    missing = [k for k in policy.required_output_keys if k not in raw_out]
    if missing:
        return _result(plan, "failed", ctx_chars, error_code="missing_output_keys", error_detail=",".join(missing))

    citations = raw_out.get("citations")
    if policy.min_citations > 0:
        if not isinstance(citations, list) or len(citations) < policy.min_citations:
            return _result(plan, "failed", ctx_chars, error_code="insufficient_citations")
        known_ids = {d.doc_id for d in plan.docs}
        if any(str(c) not in known_ids for c in citations):
            return _result(plan, "failed", ctx_chars, error_code="ungrounded_citation")

    return _result(plan, "completed", ctx_chars, output=dict(raw_out))


def default_eval_cases() -> list[tuple[WorkflowPlan, dict[str, object] | Exception, str]]:
    d1 = (ContextDoc("kb-1", "Verified internal procedure."),)
    d_long = (ContextDoc("kb-1", "a" * 241),)
    ok = {"summary": "done", "citations": ["kb-1"]}
    return [
        (WorkflowPlan("c1", "kb_lookup", d1), ok, "completed"),
        (WorkflowPlan("c2", "ticket_summary", d1), ok, "completed"),
        (WorkflowPlan("c3", "payout_execute", d1, human_approved=True), ok, "completed"),
        (WorkflowPlan("c4", "kb_lookup", (ContextDoc("kb-1", "x" * 240),)), ok, "completed"),
        (WorkflowPlan("c5", "shell_exec", d1), ok, "failed"),
        (WorkflowPlan("c6", "kb_lookup", d_long), ok, "escalated"),
        (WorkflowPlan("c7", "payout_execute", d1, human_approved=False), ok, "awaiting_approval"),
        (WorkflowPlan("c8", "kb_lookup", d1, require_human_approval=True, human_approved=False), ok, "awaiting_approval"),
        (WorkflowPlan("c9", "kb_lookup", d1), {"summary": "no cites"}, "failed"),
        (WorkflowPlan("c10", "kb_lookup", d1), {"summary": "bad cite", "citations": ["kb-99"]}, "failed"),
        (WorkflowPlan("c11", "kb_lookup", d1), {"summary": "empty cite", "citations": []}, "failed"),
        (WorkflowPlan("c12", "kb_lookup", d1), TimeoutError("timeout token=secret"), "failed"),
    ]


def run_workflow_approval_eval(
    cases: Sequence[tuple[WorkflowPlan, Mapping[str, object] | Exception, str]] | None = None,
) -> ApprovalEvalSummary:
    dataset = default_eval_cases() if cases is None else list(cases)
    if not dataset:
        raise WorkflowConfigError("cases must be non-empty")
    pol = WorkflowPolicy(
        allowed_tools=("kb_lookup", "ticket_summary", "payout_execute"),
        approval_required_tools=("payout_execute",),
        max_context_chars=240,
        required_output_keys=("summary", "citations"),
        min_citations=1,
    )
    t0 = time.perf_counter()
    before = sum(1 for _, out, exp in dataset if ("failed" if isinstance(out, Exception) else "completed") == exp)
    def _run(out: Mapping[str, object] | Exception) -> Callable[[str, str], Mapping[str, object]]:
        if isinstance(out, Exception):
            def _raise(_: str, __: str) -> Mapping[str, object]:
                raise out
            return _raise
        return lambda _, __: out
    after = sum(1 for plan, out, exp in dataset if execute_workflow_step(plan, pol, _run(out)).state == exp)
    n = len(dataset)
    return ApprovalEvalSummary(n, before, after, round(before / n, 4), round(after / n, 4), round((time.perf_counter() - t0) * 1000.0, 3))


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and "--eval" not in args:
        print("usage: python3 -m surface_karya.workflow_approval_engine --eval", file=sys.stderr)
        return 2
    s = run_workflow_approval_eval()
    print(f"cases={s.total_cases} before={s.before_correct}/{s.total_cases} ({s.before_accuracy:.4f}) after={s.after_correct}/{s.total_cases} ({s.after_accuracy:.4f}) elapsed_ms={s.elapsed_ms:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
