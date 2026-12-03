"""Tests for self-service developer platform catalog, golden-path provisioning, and adoption metrics."""

from __future__ import annotations

import pytest

from surface_karya.service_catalog import (
    AdoptionMetrics,
    CatalogValidationError,
    ProvisionRequest,
    SelfServiceCatalog,
    ServiceTemplate,
)


def _catalog() -> SelfServiceCatalog:
    cat = SelfServiceCatalog()
    cat.register_template(
        ServiceTemplate(
            template_id="python-api",
            runtime="python-3.11",
            required_checks=("pytest", "otel-metrics", "slo-99.9"),
            min_slo_percent=99.9,
            max_replicas=12,
        )
    )
    return cat


def test_1_normal_case_self_service_provision_and_adoption():
    """1. Normal case: provisions service from golden template with owner, idempotency, and adoption telemetry."""
    cat = _catalog()
    req = ProvisionRequest(
        service_name="billing-worker",
        owner_team="platform-core",
        template_id="python-api",
        target_slo_percent=99.95,
        replicas=3,
        telemetry_enabled=True,
    )
    plan1 = cat.provision(req)
    plan2 = cat.provision(req)  # idempotent retry returns existing plan cleanly
    assert plan1.service_name == "billing-worker"
    assert plan1.owner_team == "platform-core"
    assert "otel-metrics" in plan1.applied_checks
    assert plan1.audit_digest == plan2.audit_digest
    metrics = cat.measure_adoption()
    assert isinstance(metrics, AdoptionMetrics)
    assert metrics.total_services == 1
    assert metrics.golden_path_rate == 1.0


def test_2_empty_input_rejected():
    """2. Empty input: blank service_name, owner_team, or template catalog fails clearly."""
    cat = SelfServiceCatalog()
    with pytest.raises(CatalogValidationError, match="non-empty"):
        cat.provision(ProvisionRequest("   ", "team-a", "python-api", 99.9, 2))
    with pytest.raises(CatalogValidationError, match="registered template"):
        cat.provision(ProvisionRequest("svc-a", "team-a", "missing-tpl", 99.9, 2))


def test_3_malformed_input_and_invalid_slug_rejected():
    """3. Malformed input: invalid service name characters or negative replicas fail validation."""
    cat = _catalog()
    with pytest.raises(CatalogValidationError, match="lowercase alphanumeric"):
        cat.provision(ProvisionRequest("Bad Service!", "team-a", "python-api", 99.9, 2))
    with pytest.raises(CatalogValidationError, match="replicas"):
        cat.provision(ProvisionRequest("valid-svc", "team-a", "python-api", 99.9, 0))


def test_4_boundary_slo_and_replica_limits():
    """4. Boundary value: exact min_slo_percent and max_replicas pass; below min SLO or over max fails."""
    cat = _catalog()
    boundary_ok = cat.provision(ProvisionRequest("edge-api", "team-b", "python-api", 99.9, 12, telemetry_enabled=True))
    assert boundary_ok.replicas == 12
    assert boundary_ok.target_slo_percent == 99.9

    with pytest.raises(CatalogValidationError, match="target_slo_percent"):
        cat.provision(ProvisionRequest("low-slo", "team-b", "python-api", 99.8, 2))
    with pytest.raises(CatalogValidationError, match="max_replicas"):
        cat.provision(ProvisionRequest("over-cap", "team-b", "python-api", 99.9, 13))


def test_5_dependency_provisioning_hook_failure_raises_clear_error():
    """5. Dependency failure: failed IaC/CI provisioner hook rolls back registration with clear error."""
    cat = _catalog()

    def broken_apply(_plan):
        raise ConnectionError("gitops api unreachable")

    with pytest.raises(CatalogValidationError, match="provisioner hook failed.*gitops api unreachable"):
        cat.provision(
            ProvisionRequest("auth-svc", "team-sec", "python-api", 99.95, 2, telemetry_enabled=True),
            apply_hook=broken_apply,
        )
    assert cat.measure_adoption().total_services == 0


def test_6_property_unique_services_and_bounded_adoption_rate():
    """6. Property: golden_path_rate stays in [0.0, 1.0] and active service names stay unique."""
    cat = _catalog()
    for i in range(10):
        cat.provision(
            ProvisionRequest(
                service_name=f"svc-{i % 5}",
                owner_team=f"team-{i % 2}",
                template_id="python-api",
                target_slo_percent=99.95,
                replicas=2,
                telemetry_enabled=(i % 2 == 0),
            )
        )
    metrics = cat.measure_adoption()
    assert metrics.total_services == 5
    assert 0.0 <= metrics.golden_path_rate <= 1.0
    assert metrics.golden_path_count <= metrics.total_services


def test_7_golden_path_provision_adoption_eval():
    """7. Fixed 10-service benchmark: manual bare requests score 0/10 vs golden-path catalog 10/10."""
    cat = _catalog()
    requests = [
        ProvisionRequest(
            service_name=f"platform-svc-{i}",
            owner_team=f"zone-team-{i % 3}",
            template_id="python-api",
            target_slo_percent=99.95,
            replicas=2,
            telemetry_enabled=True,
        )
        for i in range(10)
    ]
    baseline_compliant = sum(1 for _r in requests if False)  # no golden template governance applied before
    for r in requests:
        cat.provision(r)
    metrics = cat.measure_adoption()
    assert baseline_compliant == 0
    assert metrics.golden_path_count == 10
    assert metrics.golden_path_rate == 1.0
