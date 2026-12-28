"""Customer auth, workflow CI gate, and verified Generative UI delivery pipeline."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .verify_repair import verify_output


class DeliveryGateError(RuntimeError):
    """Raised when a CI/workflow probe fails under fail-fast enforcement."""


@dataclass(frozen=True)
class CustomerAuthContext:
    tenant_id: str
    actor_id: str
    roles: Tuple[str, ...]
    granted_scopes: Tuple[str, ...]
    token_expires_epoch_s: float


@dataclass(frozen=True)
class DeliveryGateCheck:
    gate_id: str
    required_scope: str
    probe: Callable[[CustomerAuthContext], bool]


@dataclass(frozen=True)
class DeliveryGateReceipt:
    delivery_id: str
    passed: bool
    verdict: str
    checks_run: int
    passed_checks: int
    failed_checks: int
    surface_score: int
    blocked_gates: Tuple[str, ...]
    failed_probes: Tuple[str, ...]


@dataclass(frozen=True)
class DeliveryGateBenchmarkSummary:
    total_cases: int
    baseline_passed: int
    gated_passed: int
    baseline_accuracy: float
    gated_accuracy: float


def _validate_auth(auth: CustomerAuthContext, now_epoch_s: float) -> None:
    if not isinstance(auth, CustomerAuthContext):
        raise TypeError("auth must be a CustomerAuthContext")
    if not auth.tenant_id.strip() or not auth.actor_id.strip():
        raise ValueError("CustomerAuthContext requires non-empty tenant_id and actor_id")
    if now_epoch_s < 0.0 or auth.token_expires_epoch_s < 0.0:
        raise ValueError("now_epoch_s and token_expires_epoch_s must be non-negative")


def evaluate_delivery_gate(
    delivery_id: str,
    auth: CustomerAuthContext,
    gates: Iterable[DeliveryGateCheck],
    surface_payload: Dict[str, Any],
    *,
    now_epoch_s: float,
    min_surface_score: int = 80,
    fail_fast: bool = False,
) -> DeliveryGateReceipt:
    """Enforces tenant auth expiry & scopes, CI probes, and Generative UI rubric verification."""
    if not isinstance(delivery_id, str) or not delivery_id.strip():
        raise ValueError("delivery_id must be a non-empty string")
    _validate_auth(auth, now_epoch_s)
    gate_list = list(gates)
    if not gate_list:
        raise ValueError("gates must be a non-empty sequence of DeliveryGateCheck")
    if not isinstance(surface_payload, dict) or not surface_payload:
        raise ValueError("surface_payload must be a non-empty dictionary")
    if not (0 <= min_surface_score <= 100):
        raise ValueError("min_surface_score must lie within [0, 100]")

    surface_res = verify_output(surface_payload)
    surface_score = surface_res.score

    scopes = set(auth.granted_scopes)
    token_expired = auth.token_expires_epoch_s < now_epoch_s

    passed_checks = 0
    failed_checks = 0
    blocked_gates: List[str] = []
    failed_probes: List[str] = []
    auth_blocked = token_expired
    ci_blocked = False

    for gate in gate_list:
        if not gate.gate_id.strip() or not callable(gate.probe):
            raise ValueError("Every DeliveryGateCheck requires non-empty gate_id and callable probe")
        if token_expired or (gate.required_scope and gate.required_scope not in scopes):
            auth_blocked = True
            failed_checks += 1
            blocked_gates.append(f"{gate.gate_id}:missing_scope_or_expired")
            continue
        try:
            ok = bool(gate.probe(auth))
        except Exception as exc:
            if fail_fast:
                raise DeliveryGateError(f"Delivery gate '{gate.gate_id}' failed: {exc}") from exc
            failed_probes.append(gate.gate_id)
            failed_checks += 1
            ci_blocked = True
            blocked_gates.append(f"{gate.gate_id}:probe_error")
            continue
        if ok:
            passed_checks += 1
        else:
            failed_checks += 1
            ci_blocked = True
            blocked_gates.append(f"{gate.gate_id}:probe_failed")

    surface_ok = surface_score >= min_surface_score and not surface_res.blocking
    if auth_blocked:
        verdict = "BLOCKED_AUTH"
    elif ci_blocked:
        verdict = "BLOCKED_CI_GATE"
    elif not surface_ok:
        verdict = "FAILED_SURFACE"
    else:
        verdict = "READY_TO_SHIP"

    return DeliveryGateReceipt(
        delivery_id=delivery_id,
        passed=(verdict == "READY_TO_SHIP"),
        verdict=verdict,
        checks_run=len(gate_list),
        passed_checks=passed_checks,
        failed_checks=failed_checks,
        surface_score=surface_score,
        blocked_gates=tuple(blocked_gates),
        failed_probes=tuple(failed_probes),
    )


def _naive_probe_only_baseline(gates: List[DeliveryGateCheck], auth: CustomerAuthContext) -> str:
    """Naive check ignoring auth expiry, scope permissions, and UI verification."""
    try:
        return "READY_TO_SHIP" if all(g.probe(auth) for g in gates) else "BLOCKED_CI_GATE"
    except Exception:
        return "BLOCKED_CI_GATE"


def run_delivery_gate_benchmark() -> DeliveryGateBenchmarkSummary:
    """Benchmarks full auth+CI+UI delivery gating vs probe-only baseline across 12 cases."""
    good_ui = {"surface_id": "s-1", "component_type": "card", "title": "Deploy Plan", "status": "ready", "confidence_score": 0.9, "props": {"env": "prod"}}
    bad_ui = {"surface_id": "s-2", "component_type": "unknown_widget", "title": "", "status": "err", "confidence_score": 2.0, "props": {}}
    valid_auth = CustomerAuthContext("tenant-1", "u1", ("op",), ("workflow:run", "deploy:prod"), 2000.0)
    expired_auth = CustomerAuthContext("tenant-1", "u1", ("op",), ("workflow:run", "deploy:prod"), 900.0)
    no_deploy_auth = CustomerAuthContext("tenant-1", "u1", ("viewer",), ("workflow:run",), 2000.0)

    g_pass = [DeliveryGateCheck("ci-1", "deploy:prod", lambda _a: True)]
    g_fail = [DeliveryGateCheck("ci-2", "deploy:prod", lambda _a: False)]
    g_err = [DeliveryGateCheck("ci-3", "deploy:prod", lambda _a: (_ for _ in ()).throw(TimeoutError("runner offline")))]
    g_multi = [DeliveryGateCheck("ci-a", "workflow:run", lambda _a: True), DeliveryGateCheck("ci-b", "deploy:prod", lambda _a: True)]

    cases = [
        ("c1", valid_auth, g_pass, good_ui, "READY_TO_SHIP"),
        ("c2", expired_auth, g_pass, good_ui, "BLOCKED_AUTH"),
        ("c3", no_deploy_auth, g_pass, good_ui, "BLOCKED_AUTH"),
        ("c4", valid_auth, g_fail, good_ui, "BLOCKED_CI_GATE"),
        ("c5", valid_auth, g_err, good_ui, "BLOCKED_CI_GATE"),
        ("c6", valid_auth, g_pass, bad_ui, "FAILED_SURFACE"),
        ("c7", expired_auth, g_pass, bad_ui, "BLOCKED_AUTH"),
        ("c8", no_deploy_auth, g_multi, good_ui, "BLOCKED_AUTH"),
        ("c9", valid_auth, g_multi, good_ui, "READY_TO_SHIP"),
        ("c10", valid_auth, g_multi, bad_ui, "FAILED_SURFACE"),
        ("c11", CustomerAuthContext("tenant-1", "u1", ("op",), ("deploy:prod",), 1000.0), g_pass, good_ui, "READY_TO_SHIP"),
        ("c12", CustomerAuthContext("tenant-1", "u1", ("op",), (), 2000.0), g_pass, good_ui, "BLOCKED_AUTH"),
    ]
    base_ok = sum(1 for _cid, auth, gates, _ui, exp in cases if _naive_probe_only_baseline(gates, auth) == exp)
    gated_ok = sum(
        1 for cid, auth, gates, ui, exp in cases
        if evaluate_delivery_gate(cid, auth, gates, ui, now_epoch_s=1000.0).verdict == exp
    )
    total = len(cases)
    return DeliveryGateBenchmarkSummary(total, base_ok, gated_ok, round(base_ok / total, 4), round(gated_ok / total, 4))
