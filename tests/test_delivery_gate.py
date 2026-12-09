import pytest

from surface_karya import (
    CustomerAuthContext,
    DeliveryGateCheck,
    DeliveryGateError,
    evaluate_delivery_gate,
    run_delivery_gate_benchmark,
)


def _valid_surface():
    return {
        "surface_id": "deploy-card-1",
        "component_type": "card",
        "title": "Deployment Readiness",
        "status": "pending",
        "confidence_score": 0.95,
        "props": {"tenant": "acme"},
    }


def _valid_auth(expires_s: float = 2000.0):
    return CustomerAuthContext("tenant-acme", "eng-1", ("operator",), ("workflow:run", "deploy:prod"), expires_s)


def test_delivery_gate_normal_ship_ready():
    gates = [
        DeliveryGateCheck("unit-tests", "workflow:run", lambda _ctx: True),
        DeliveryGateCheck("migration-check", "deploy:prod", lambda _ctx: True),
    ]
    rep = evaluate_delivery_gate("rel-1", _valid_auth(), gates, _valid_surface(), now_epoch_s=1000.0)
    assert rep.passed is True
    assert rep.verdict == "READY_TO_SHIP"
    assert rep.checks_run == 2
    assert rep.blocked_gates == ()
    assert rep.failed_probes == ()
    assert rep.surface_score >= 80


def test_delivery_gate_empty_inputs():
    with pytest.raises(ValueError, match="gates"):
        evaluate_delivery_gate("rel-1", _valid_auth(), [], _valid_surface(), now_epoch_s=1000.0)
    with pytest.raises(ValueError, match="tenant_id"):
        evaluate_delivery_gate("rel-1", CustomerAuthContext("  ", "u1", ("op",), ("deploy:prod",), 2000.0), [DeliveryGateCheck("g1", "deploy:prod", lambda _c: True)], _valid_surface(), now_epoch_s=1000.0)


def test_delivery_gate_malformed_inputs():
    gates = [DeliveryGateCheck("g1", "workflow:run", lambda _c: True)]
    with pytest.raises(ValueError, match="now_epoch_s"):
        evaluate_delivery_gate("rel-1", _valid_auth(), gates, _valid_surface(), now_epoch_s=-10.0)
    with pytest.raises(ValueError, match="min_surface_score"):
        evaluate_delivery_gate("rel-1", _valid_auth(), gates, _valid_surface(), now_epoch_s=1000.0, min_surface_score=105)


def test_delivery_gate_boundary_token_expiry_and_surface_score():
    gates = [DeliveryGateCheck("g1", "workflow:run", lambda _c: True)]
    at_boundary = evaluate_delivery_gate("rel-eq", _valid_auth(expires_s=1000.0), gates, _valid_surface(), now_epoch_s=1000.0)
    assert at_boundary.verdict == "READY_TO_SHIP"

    expired = evaluate_delivery_gate("rel-exp", _valid_auth(expires_s=999.9), gates, _valid_surface(), now_epoch_s=1000.0)
    assert expired.verdict == "BLOCKED_AUTH"
    assert expired.passed is False


def test_delivery_gate_probe_timeout_containment_and_fail_fast():
    def flaky_ci(_ctx: CustomerAuthContext) -> bool:
        raise TimeoutError("ci runner timed out")

    gates = [DeliveryGateCheck("integration-ci", "workflow:run", flaky_ci)]
    contained = evaluate_delivery_gate("rel-out", _valid_auth(), gates, _valid_surface(), now_epoch_s=1000.0, fail_fast=False)
    assert contained.verdict == "BLOCKED_CI_GATE"
    assert contained.failed_probes == ("integration-ci",)

    with pytest.raises(DeliveryGateError, match="integration-ci"):
        evaluate_delivery_gate("rel-strict", _valid_auth(), gates, _valid_surface(), now_epoch_s=1000.0, fail_fast=True)


def test_delivery_gate_property_invariants_and_benchmark():
    limited_auth = CustomerAuthContext("tenant-acme", "eng-1", ("viewer",), ("workflow:run",), 2000.0)
    gates = [DeliveryGateCheck("prod-deploy", "deploy:prod", lambda _c: True)]
    rep = evaluate_delivery_gate("rel-noscope", limited_auth, gates, _valid_surface(), now_epoch_s=1000.0)
    assert rep.verdict == "BLOCKED_AUTH"
    assert rep.passed is False
    assert rep.checks_run == rep.passed_checks + rep.failed_checks

    bench = run_delivery_gate_benchmark()
    assert bench.total_cases == 12
    assert bench.gated_passed == 12
    assert bench.gated_accuracy > bench.baseline_accuracy
