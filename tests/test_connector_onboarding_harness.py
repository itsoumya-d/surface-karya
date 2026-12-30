from __future__ import annotations

import json
from pathlib import Path
import pytest

from surface_karya.connector_onboarding_harness import (
    ConnectorManifest,
    OnboardingHarnessError,
    evaluate_onboarding_file,
    run_onboarding_benchmark,
    validate_connector_onboarding,
)


def _m(**kw) -> ConnectorManifest:
    base = dict(
        connector_id="okta-sync",
        version="1.0.0",
        auth_scheme="oauth2",
        secret_ref="vault://connectors/okta-sync",
        endpoints=("/users", "/groups"),
        webhook_signature_header="X-Signature-256",
        idempotency_supported=True,
        skill_tools=("list_users", "sync_groups"),
        timeout_ms=3000,
    )
    return ConnectorManifest(**{**base, **kw})


def test_normal_connector_onboarding_passes():
    res = validate_connector_onboarding(_m())
    assert res.status == "READY"
    assert res.exit_code == 0
    assert res.passed_checks == res.total_checks == 7
    assert res.findings == ()


def test_empty_and_missing_inputs_rejected():
    for bad in (
        lambda: validate_connector_onboarding(_m(connector_id="  ")),
        lambda: validate_connector_onboarding(_m(endpoints=())),
        lambda: validate_connector_onboarding(_m(skill_tools=())),
        lambda: evaluate_onboarding_file(Path("/tmp/no-such-connector-99999.json")),
    ):
        with pytest.raises(OnboardingHarnessError):
            bad()


def test_malformed_inputs_and_invalid_json_rejected(tmp_path: Path):
    for bad in (
        lambda: validate_connector_onboarding(_m(version="not-semver")),
        lambda: validate_connector_onboarding(_m(auth_scheme="basic_plain")),
        lambda: validate_connector_onboarding(_m(endpoints=("users-no-slash",))),
        lambda: validate_connector_onboarding(_m(timeout_ms=0)),
    ):
        with pytest.raises(OnboardingHarnessError):
            bad()
    p = tmp_path / "bad.json"
    p.write_text("{bad-json", encoding="utf-8")
    with pytest.raises(OnboardingHarnessError):
        evaluate_onboarding_file(p)


def test_boundary_values_and_secret_hygiene():
    assert validate_connector_onboarding(_m(timeout_ms=10000)).status == "READY"
    assert validate_connector_onboarding(_m(timeout_ms=10001)).status == "BLOCKED"
    assert validate_connector_onboarding(_m(secret_ref="sk-live1234567890")).status == "BLOCKED"
    assert validate_connector_onboarding(_m(secret_ref="vault://connectors/okta")).status == "READY"


def test_dependency_probe_failure_and_redaction():
    def _timeout(_cid: str):
        raise TimeoutError("probe timeout with Bearer supersecretvalue123")

    with pytest.raises(OnboardingHarnessError) as exc:
        validate_connector_onboarding(_m(), sanity_probe=_timeout)
    assert "supersecretvalue123" not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)

    bad = validate_connector_onboarding(_m(), sanity_probe=lambda _: {"ok": False, "detail": "AKIAIOSFODNN7EXAMPLE"})
    assert bad.status == "BLOCKED"
    assert "AKIAIOSFODNN7EXAMPLE" not in json.dumps([f.detail for f in bad.findings])


def test_property_blocking_invariant_and_benchmark(tmp_path: Path):
    bench = run_onboarding_benchmark()
    assert bench == {
        "baseline_blocked": 0,
        "faulty_blocked": 8,
        "faulty_total": 8,
        "valid_ready": 4,
        "valid_total": 4,
    }
    # Adding extra endpoints/skills cannot override missing idempotency or webhook signature.
    blocked = validate_connector_onboarding(
        _m(idempotency_supported=False, endpoints=("/users", "/groups", "/audit", "/roles"))
    )
    assert blocked.status == "BLOCKED"

    f = tmp_path / "conn.json"
    f.write_text(json.dumps({
        "connector_id": "iam-sync",
        "version": "1.2.0",
        "auth_scheme": "oidc",
        "secret_ref": "vault://connectors/iam",
        "endpoints": ["/identities"],
        "webhook_signature_header": "X-Webhook-Sig",
        "idempotency_supported": True,
        "skill_tools": ["fetch_identity"],
        "timeout_ms": 2000,
    }), encoding="utf-8")
    assert evaluate_onboarding_file(f).exit_code == 0
