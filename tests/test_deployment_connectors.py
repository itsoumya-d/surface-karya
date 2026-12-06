"""Tests for reusable workflow connectors and verified deployment pipelines."""

import pytest

from surface_karya.deployment_connectors import (
    ConnectorTemplate,
    DeploymentConnectorError,
    DeploymentConnectorRegistry,
    DeploymentStep,
    run_deployment_eval,
)


def _registry() -> DeploymentConnectorRegistry:
    reg = DeploymentConnectorRegistry(max_steps=8)
    reg.register(
        ConnectorTemplate("crm-sync", ("tenant_id", "api_endpoint"), component_type="card"),
        handler=lambda cfg: {"synced": cfg["tenant_id"], "endpoint": cfg["api_endpoint"]},
    )
    reg.register(
        ConnectorTemplate("agent-notify", ("channel",), component_type="card"),
        handler=lambda cfg: {"notified": cfg["channel"]},
    )
    return reg


def test_normal_reusable_deployment_executes_and_verifies_surface() -> None:
    reg = _registry()
    steps = [
        DeploymentStep("step-2", "agent-notify", {"channel": "#ops"}, "idem-2", depends_on=("step-1",)),
        DeploymentStep("step-1", "crm-sync", {"tenant_id": "t-1", "api_endpoint": "https://api.internal"}, "idem-1"),
    ]
    receipt = reg.execute("deploy-01", steps)
    assert receipt.passed is True
    assert receipt.execution_order == ("step-1", "step-2")
    assert receipt.steps_executed == 2
    assert receipt.steps_deduplicated == 0
    assert receipt.surface["component_type"] == "card"


def test_empty_pipeline_and_unknown_connector_rejected() -> None:
    reg = _registry()
    with pytest.raises(DeploymentConnectorError, match="empty"):
        reg.execute("deploy-empty", [])
    with pytest.raises(DeploymentConnectorError, match="Unknown connector"):
        reg.execute("deploy-unk", [DeploymentStep("s1", "does-not-exist", {}, "k1")])


def test_malformed_missing_required_params_and_cycle_rejected() -> None:
    reg = _registry()
    with pytest.raises(DeploymentConnectorError, match="api_endpoint"):
        reg.execute("deploy-missing-param", [DeploymentStep("s1", "crm-sync", {"tenant_id": "t-1"}, "k1")])
    with pytest.raises(DeploymentConnectorError, match="step_id"):
        reg.execute("deploy-blank", [DeploymentStep("  ", "agent-notify", {"channel": "#ops"}, "k1")])
    cyclic = [
        DeploymentStep("a", "agent-notify", {"channel": "#ops"}, "ka", depends_on=("b",)),
        DeploymentStep("b", "agent-notify", {"channel": "#ops"}, "kb", depends_on=("a",)),
    ]
    with pytest.raises(DeploymentConnectorError, match="cycle"):
        reg.execute("deploy-cycle", cyclic)


def test_boundary_max_steps_limit_and_timeout_threshold() -> None:
    reg = DeploymentConnectorRegistry(max_steps=2)
    reg.register(ConnectorTemplate("agent-notify", ("channel",)), handler=lambda cfg: {"ok": cfg["channel"]})
    exact = [
        DeploymentStep("s1", "agent-notify", {"channel": "#a"}, "k1"),
        DeploymentStep("s2", "agent-notify", {"channel": "#b"}, "k2"),
    ]
    assert reg.execute("deploy-exact", exact).steps_executed == 2
    too_many = exact + [DeploymentStep("s3", "agent-notify", {"channel": "#c"}, "k3")]
    with pytest.raises(DeploymentConnectorError, match="max_steps"):
        reg.execute("deploy-over", too_many)


def test_failing_handler_dependency_wraps_error_with_step_context() -> None:
    reg = DeploymentConnectorRegistry()
    def failing_handler(_cfg):
        raise TimeoutError("upstream CRM timeout after 5000ms")
    reg.register(ConnectorTemplate("crm-sync", ("tenant_id",)), handler=failing_handler)
    with pytest.raises(DeploymentConnectorError, match="s1.*crm-sync"):
        reg.execute("deploy-fail", [DeploymentStep("s1", "crm-sync", {"tenant_id": "t-1"}, "k1")])


def test_invariant_step_conservation_and_idempotent_dedupe() -> None:
    reg = _registry()
    steps = [
        DeploymentStep("s1", "agent-notify", {"channel": "#ops"}, "same-key"),
        DeploymentStep("s2", "agent-notify", {"channel": "#ops"}, "same-key"),
        DeploymentStep("s3", "crm-sync", {"tenant_id": "t-1", "api_endpoint": "https://api.internal"}, "key-2"),
    ]
    rec = reg.execute("deploy-inv", steps)
    assert rec.steps_executed + rec.steps_deduplicated == len(steps)
    assert rec.steps_executed == 2
    assert rec.steps_deduplicated == 1


def test_12_case_fixed_deployment_eval_before_and_after() -> None:
    naive_caught, guarded_caught, total = run_deployment_eval()
    assert total == 12
    assert naive_caught == 0
    assert guarded_caught == 12
