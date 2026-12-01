"""Care Assistant Agent Workflow Engine.

Orchestrates agentic clinical tool workflows with permission boundaries,
execution budgets, and human-in-the-loop review checkpoints for healthcare workflows.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional


class ToolPermission(str, Enum):
    """Access tier defining tool invocation boundaries."""

    READ_ONLY = "read_only"
    WRITE_AUDITED = "write_audited"
    RESTRICTED_HIGH_RISK = "restricted_high_risk"


class StepExecutionStatus(str, Enum):
    """State lifecycle of an individual agent workflow step."""

    PENDING = "pending"
    AWAITING_HUMAN_REVIEW = "awaiting_human_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    COMPLETED = "completed"
    FAILED = "failed"


class WorkflowGovernanceError(ValueError):
    """Base exception for workflow governance, budget, and validation violations."""


class ToolNotFoundError(WorkflowGovernanceError):
    """Raised when an unmapped tool is requested in a workflow step."""


class BudgetExceededError(WorkflowGovernanceError):
    """Raised when an execution step count or latency budget is exceeded."""


class UnauthorizedToolActionError(WorkflowGovernanceError):
    """Raised when a rejected or unpermitted tool action is attempted."""


class HumanReviewRequiredError(WorkflowGovernanceError):
    """Raised when attempting execution on a step awaiting physician/human review."""


@dataclass(frozen=True)
class ToolDefinition:
    """Registered application service or tool specification."""

    tool_id: str
    name: str
    description: str
    permission: ToolPermission
    requires_human_review: bool = False
    timeout_ms: int = 5000


@dataclass
class WorkflowStep:
    """Configured step in an agent execution plan."""

    step_id: str
    tool_id: str
    inputs: Dict[str, Any]
    require_human_checkpoint: bool = False
    status: StepExecutionStatus = StepExecutionStatus.PENDING
    output: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    latency_ms: float = 0.0
    reviewer_id: Optional[str] = None
    review_notes: Optional[str] = None


@dataclass(frozen=True)
class ExecutionBudget:
    """Resource boundaries for agent execution plans."""

    max_steps: int = 10
    max_total_timeout_ms: int = 30000
    max_consecutive_failures: int = 2


@dataclass
class WorkflowPlan:
    """Structured execution plan for care assistant workflows."""

    plan_id: str
    patient_context: Dict[str, Any]
    steps: List[WorkflowStep]
    budget: ExecutionBudget
    created_at: float = field(default_factory=time.time)
    completed: bool = False


class CareAssistantWorkflowEngine:
    """Executes multi-step agent tool workflows with permission and review governance."""

    def __init__(self) -> None:
        self._tools: Dict[str, ToolDefinition] = {}
        self._handlers: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}
        self._plans: Dict[str, WorkflowPlan] = {}

    def register_tool(
        self,
        tool: ToolDefinition,
        handler: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        """Register a tool with its associated permission tier and execution handler."""
        if not tool.tool_id.strip():
            raise WorkflowGovernanceError("tool_id cannot be empty")
        if not tool.name.strip():
            raise WorkflowGovernanceError("tool name cannot be empty")
        if tool.timeout_ms <= 0:
            raise WorkflowGovernanceError("tool timeout_ms must be positive")

        self._tools[tool.tool_id] = tool
        self._handlers[tool.tool_id] = handler

    def create_plan(
        self,
        patient_context: Dict[str, Any],
        steps: List[WorkflowStep],
        budget: Optional[ExecutionBudget] = None,
    ) -> WorkflowPlan:
        """Create and validate a new workflow execution plan."""
        if not steps:
            raise WorkflowGovernanceError("Workflow must contain at least one step")

        effective_budget = budget or ExecutionBudget()
        if len(steps) > effective_budget.max_steps:
            raise BudgetExceededError(
                f"Workflow step count {len(steps)} exceeds budget of {effective_budget.max_steps}"
            )

        for step in steps:
            if step.tool_id not in self._tools:
                raise ToolNotFoundError(f"Tool {step.tool_id} is not registered")

        plan_id = f"plan-{uuid.uuid4().hex[:8]}"
        plan = WorkflowPlan(
            plan_id=plan_id,
            patient_context=patient_context,
            steps=steps,
            budget=effective_budget,
        )
        self._plans[plan_id] = plan
        return plan

    def get_plan(self, plan_id: str) -> Optional[WorkflowPlan]:
        """Retrieve a workflow plan by identifier."""
        return self._plans.get(plan_id)

    def execute_next_step(self, plan_id: str) -> WorkflowStep:
        """Execute the next eligible step in the workflow, pausing at review checkpoints."""
        plan = self._plans.get(plan_id)
        if not plan:
            raise WorkflowGovernanceError(f"Workflow plan {plan_id} not found")

        pending_step: Optional[WorkflowStep] = None
        for step in plan.steps:
            if step.status in (
                StepExecutionStatus.PENDING,
                StepExecutionStatus.AWAITING_HUMAN_REVIEW,
                StepExecutionStatus.APPROVED,
            ):
                pending_step = step
                break

        if not pending_step:
            plan.completed = True
            return plan.steps[-1]

        tool = self._tools[pending_step.tool_id]
        handler = self._handlers[pending_step.tool_id]

        needs_review = (
            pending_step.require_human_checkpoint
            or tool.requires_human_review
            or tool.permission == ToolPermission.RESTRICTED_HIGH_RISK
        )

        if needs_review and pending_step.status != StepExecutionStatus.APPROVED:
            pending_step.status = StepExecutionStatus.AWAITING_HUMAN_REVIEW
            return pending_step

        start_time = time.perf_counter()
        try:
            output = handler(pending_step.inputs)
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0

            if elapsed_ms > tool.timeout_ms:
                raise WorkflowGovernanceError(
                    f"Tool {tool.tool_id} exceeded execution timeout ({elapsed_ms:.1f}ms > {tool.timeout_ms}ms)"
                )

            pending_step.output = output
            pending_step.latency_ms = elapsed_ms
            pending_step.status = StepExecutionStatus.COMPLETED
        except Exception as exc:
            pending_step.error = str(exc)
            pending_step.status = StepExecutionStatus.FAILED
            raise

        if all(s.status == StepExecutionStatus.COMPLETED for s in plan.steps):
            plan.completed = True

        return pending_step

    def submit_human_review(
        self,
        plan_id: str,
        step_index: int,
        reviewer_id: str,
        approved: bool,
        notes: str = "",
    ) -> None:
        """Submit a clinical reviewer decision for a step awaiting review."""
        plan = self._plans.get(plan_id)
        if not plan:
            raise WorkflowGovernanceError(f"Workflow plan {plan_id} not found")
        if not reviewer_id.strip():
            raise WorkflowGovernanceError("reviewer_id cannot be empty")
        if step_index < 0 or step_index >= len(plan.steps):
            raise IndexError(f"Step index {step_index} out of bounds")

        step = plan.steps[step_index]
        if step.status != StepExecutionStatus.AWAITING_HUMAN_REVIEW:
            raise WorkflowGovernanceError(
                f"Step is not awaiting review (current status: {step.status.value})"
            )

        step.reviewer_id = reviewer_id
        step.review_notes = notes
        step.status = (
            StepExecutionStatus.APPROVED if approved else StepExecutionStatus.REJECTED
        )

    def run_to_checkpoint_or_completion(self, plan_id: str) -> List[WorkflowStep]:
        """Execute steps iteratively until a human review checkpoint, error, or completion."""
        executed: List[WorkflowStep] = []
        plan = self._plans.get(plan_id)
        if not plan:
            raise WorkflowGovernanceError(f"Workflow plan {plan_id} not found")

        while not plan.completed:
            step = self.execute_next_step(plan_id)
            executed.append(step)
            if step.status == StepExecutionStatus.AWAITING_HUMAN_REVIEW:
                break
            if step.status == StepExecutionStatus.FAILED:
                break

        return executed
