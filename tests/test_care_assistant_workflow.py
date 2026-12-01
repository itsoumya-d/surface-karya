"""Tests for Care Assistant Agent Workflow Engine."""

import time
import pytest

from surface_karya.care_assistant_workflow import (
    BudgetExceededError,
    CareAssistantWorkflowEngine,
    ExecutionBudget,
    StepExecutionStatus,
    ToolDefinition,
    ToolNotFoundError,
    ToolPermission,
    WorkflowGovernanceError,
    WorkflowStep,
)


@pytest.fixture
def workflow_engine() -> CareAssistantWorkflowEngine:
    engine = CareAssistantWorkflowEngine()
    engine.register_tool(
        ToolDefinition(
            tool_id="retrieve_patient_records",
            name="Retrieve Records",
            description="Fetch clinical history and chronic condition indicators",
            permission=ToolPermission.READ_ONLY,
            timeout_ms=1000,
        ),
        handler=lambda inp: {"patient_id": inp["patient_id"], "chronic_conditions": ["Type 2 Diabetes", "Hypertension"]},
    )
    engine.register_tool(
        ToolDefinition(
            tool_id="compute_risk_score",
            name="Compute Risk",
            description="Evaluate chronic disease progression risk",
            permission=ToolPermission.READ_ONLY,
            timeout_ms=1000,
        ),
        handler=lambda inp: {"risk_tier": "High", "score": 0.88, "recommended_action": "Early intervention review"},
    )
    engine.register_tool(
        ToolDefinition(
            tool_id="schedule_clinical_intervention",
            name="Schedule Intervention",
            description="Book high-risk specialist appointment",
            permission=ToolPermission.RESTRICTED_HIGH_RISK,
            requires_human_review=True,
            timeout_ms=1000,
        ),
        handler=lambda inp: {"booking_id": "bk-1029", "scheduled": True, "provider": "Endocrinologist"},
    )
    return engine


def test_care_workflow_execution_normal(workflow_engine: CareAssistantWorkflowEngine) -> None:
    """1. Normal case: multi-step workflow executes with human review checkpoint approval."""
    steps = [
        WorkflowStep("step-1", "retrieve_patient_records", {"patient_id": "pat-100"}),
        WorkflowStep("step-2", "compute_risk_score", {"patient_id": "pat-100"}),
        WorkflowStep("step-3", "schedule_clinical_intervention", {"patient_id": "pat-100"}, require_human_checkpoint=True),
    ]
    plan = workflow_engine.create_plan({"patient_id": "pat-100"}, steps)
    assert plan.completed is False

    # Execute first two steps
    executed = workflow_engine.run_to_checkpoint_or_completion(plan.plan_id)
    assert len(executed) == 3
    assert executed[0].status == StepExecutionStatus.COMPLETED
    assert executed[1].status == StepExecutionStatus.COMPLETED
    # Third step pauses for human review
    assert executed[2].status == StepExecutionStatus.AWAITING_HUMAN_REVIEW
    assert plan.completed is False

    # Physician approves the intervention
    workflow_engine.submit_human_review(
        plan_id=plan.plan_id,
        step_index=2,
        reviewer_id="dr_smith",
        approved=True,
        notes="Approved: patient risk score warrants endocrine consultation.",
    )
    assert plan.steps[2].status == StepExecutionStatus.APPROVED

    # Resume to completion
    final_step = workflow_engine.execute_next_step(plan.plan_id)
    assert final_step.status == StepExecutionStatus.COMPLETED
    assert final_step.output == {"booking_id": "bk-1029", "scheduled": True, "provider": "Endocrinologist"}
    assert plan.completed is True


def test_care_workflow_empty_steps_or_empty_tool_fails(workflow_engine: CareAssistantWorkflowEngine) -> None:
    """2. Empty input: empty steps list or empty tool attributes rejected with WorkflowGovernanceError."""
    with pytest.raises(WorkflowGovernanceError, match="must contain at least one step"):
        workflow_engine.create_plan({"patient_id": "pat-empty"}, [])

    with pytest.raises(WorkflowGovernanceError, match="tool_id cannot be empty"):
        workflow_engine.register_tool(
            ToolDefinition("", "Name", "Desc", ToolPermission.READ_ONLY),
            handler=lambda x: {},
        )

    with pytest.raises(WorkflowGovernanceError, match="tool name cannot be empty"):
        workflow_engine.register_tool(
            ToolDefinition("tool-empty-name", "   ", "Desc", ToolPermission.READ_ONLY),
            handler=lambda x: {},
        )


def test_care_workflow_malformed_inputs_or_negative_timeout(workflow_engine: CareAssistantWorkflowEngine) -> None:
    """3. Malformed input: non-positive timeouts or empty reviewer ID rejected."""
    with pytest.raises(WorkflowGovernanceError, match="timeout_ms must be positive"):
        workflow_engine.register_tool(
            ToolDefinition("bad-to", "Bad Timeout", "Desc", ToolPermission.READ_ONLY, timeout_ms=0),
            handler=lambda x: {},
        )

    with pytest.raises(WorkflowGovernanceError, match="timeout_ms must be positive"):
        workflow_engine.register_tool(
            ToolDefinition("neg-to", "Neg Timeout", "Desc", ToolPermission.READ_ONLY, timeout_ms=-100),
            handler=lambda x: {},
        )

    plan = workflow_engine.create_plan(
        {"patient_id": "pat-test"},
        [WorkflowStep("s1", "schedule_clinical_intervention", {"patient_id": "pat-test"})],
    )
    workflow_engine.execute_next_step(plan.plan_id)

    with pytest.raises(WorkflowGovernanceError, match="reviewer_id cannot be empty"):
        workflow_engine.submit_human_review(plan.plan_id, 0, "   ", approved=True)


def test_care_workflow_budget_step_boundary(workflow_engine: CareAssistantWorkflowEngine) -> None:
    """4. Boundary value: exact budget limit accepted, limit + 1 rejected with BudgetExceededError."""
    budget = ExecutionBudget(max_steps=3)
    valid_steps = [
        WorkflowStep(f"s-{i}", "retrieve_patient_records", {"patient_id": "pat-1"}) for i in range(3)
    ]
    plan = workflow_engine.create_plan({"patient_id": "pat-1"}, valid_steps, budget)
    assert len(plan.steps) == 3

    excess_steps = [
        WorkflowStep(f"s-{i}", "retrieve_patient_records", {"patient_id": "pat-1"}) for i in range(4)
    ]
    with pytest.raises(BudgetExceededError, match="exceeds budget"):
        workflow_engine.create_plan({"patient_id": "pat-1"}, excess_steps, budget)


def test_care_workflow_missing_tool_or_timeout_failure() -> None:
    """5. Failure handling: missing tool fails plan creation; handler exceeding timeout is halted."""
    engine = CareAssistantWorkflowEngine()
    engine.register_tool(
        ToolDefinition("slow_query", "Slow Tool", "Simulates latency spike", ToolPermission.READ_ONLY, timeout_ms=50),
        handler=lambda x: (time.sleep(0.08), {"data": "ok"})[1],
    )

    with pytest.raises(ToolNotFoundError, match="is not registered"):
        engine.create_plan({"patient_id": "p"}, [WorkflowStep("s1", "unregistered_tool", {})])

    slow_plan = engine.create_plan({"patient_id": "p"}, [WorkflowStep("s1", "slow_query", {})])
    with pytest.raises(WorkflowGovernanceError, match="exceeded execution timeout"):
        engine.execute_next_step(slow_plan.plan_id)

    assert slow_plan.steps[0].status == StepExecutionStatus.FAILED


def test_care_workflow_human_review_checkpoint_invariant(workflow_engine: CareAssistantWorkflowEngine) -> None:
    """6. Invariant property: high-risk tools NEVER execute without explicit prior physician approval."""
    steps = [
        WorkflowStep("step-restricted", "schedule_clinical_intervention", {"patient_id": "pat-99"}),
    ]
    plan = workflow_engine.create_plan({"patient_id": "pat-99"}, steps)

    # First execution must immediately halt at AWAITING_HUMAN_REVIEW without touching handler
    step = workflow_engine.execute_next_step(plan.plan_id)
    assert step.status == StepExecutionStatus.AWAITING_HUMAN_REVIEW
    assert step.output is None

    # Rejection keeps output None and step remains REJECTED
    workflow_engine.submit_human_review(
        plan_id=plan.plan_id,
        step_index=0,
        reviewer_id="dr_jones",
        approved=False,
        notes="Contraindication observed; do not schedule.",
    )
    assert plan.steps[0].status == StepExecutionStatus.REJECTED
    assert plan.steps[0].output is None
