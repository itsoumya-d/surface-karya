"""Unit tests for the tenant-scoped REST/MCP connector gateway."""

from __future__ import annotations

import pytest

from surface_karya.tenant_connector_gateway import (
    ConnectorSpec,
    TenantConnectorGateway,
    TenantRequest,
    TenantToken,
    run_gateway_eval,
)


def _gateway() -> TenantConnectorGateway:
    gw = TenantConnectorGateway(max_payload_bytes=512)
    gw.register(
        ConnectorSpec(
            name="crm_sync",
            kind="rest",
            allowed_tenants=("t_acme",),
            required_scopes=("crm:write",),
            required_fields=("account_id",),
        ),
        lambda payload: {"status": "synced", "account_id": payload["account_id"], "api_key": "super-secret"},
    )
    gw.register(
        ConnectorSpec(
            name="idp_lookup",
            kind="mcp",
            allowed_tenants=("t_acme", "t_beta"),
            required_scopes=("idp:read",),
            required_fields=("user_email",),
        ),
        lambda payload: {"active": True, "user_email": payload["user_email"]},
    )
    return gw


def _token(tenant_id: str = "t_acme", scopes: tuple[str, ...] = ("crm:write", "idp:read"), expires_at_ms: int = 20_000) -> TenantToken:
    return TenantToken(subject="svc-agent", tenant_id=tenant_id, scopes=scopes, expires_at_ms=expires_at_ms)


def test_normal_case_dispatches_and_redacts_secrets() -> None:
    gw = _gateway()
    res = gw.dispatch(
        TenantRequest("crm_sync", "idem-1", {"account_id": "acc_1"}),
        _token(),
        now_ms=10_000,
    )
    assert res.allowed is True
    assert res.error is None
    assert res.response == {"status": "synced", "account_id": "acc_1", "api_key": "[REDACTED]"}


def test_empty_input_denies_blank_connector_and_idempotency_key() -> None:
    gw = _gateway()
    res = gw.dispatch(
        TenantRequest("  ", "", {"account_id": "acc_1"}),
        _token(),
        now_ms=10_000,
    )
    assert res.allowed is False
    assert res.error is not None
    assert "connector" in res.error or "idempotency" in res.error


def test_malformed_input_blocks_missing_fields_cross_tenant_and_bad_scope() -> None:
    gw = _gateway()
    missing_field = gw.dispatch(TenantRequest("crm_sync", "idem-2", {}), _token(), now_ms=10_000)
    assert missing_field.allowed is False
    assert "account_id" in (missing_field.error or "")

    cross_tenant = gw.dispatch(
        TenantRequest("crm_sync", "idem-3", {"account_id": "acc_2"}),
        _token(tenant_id="t_beta"),
        now_ms=10_000,
    )
    assert cross_tenant.allowed is False
    assert "tenant" in (cross_tenant.error or "")

    bad_scope = gw.dispatch(
        TenantRequest("crm_sync", "idem-4", {"account_id": "acc_3"}),
        _token(scopes=("idp:read",)),
        now_ms=10_000,
    )
    assert bad_scope.allowed is False
    assert "scope" in (bad_scope.error or "")


def test_boundary_values_for_token_expiry_and_payload_bytes() -> None:
    gw = _gateway()
    expired_exact = gw.dispatch(
        TenantRequest("crm_sync", "idem-5", {"account_id": "acc_1"}),
        _token(expires_at_ms=10_000),
        now_ms=10_000,
    )
    assert expired_exact.allowed is False
    assert "expired" in (expired_exact.error or "")

    oversized = gw.dispatch(
        TenantRequest("crm_sync", "idem-6", {"account_id": "x" * 600}),
        _token(),
        now_ms=10_000,
    )
    assert oversized.allowed is False
    assert "payload" in (oversized.error or "")


def test_dependency_failure_handler_exception_and_duplicate_idempotency() -> None:
    gw = TenantConnectorGateway()
    gw.register(
        ConnectorSpec("flaky", "rest", ("t_acme",), ("read",), ("id",)),
        lambda _p: (_ for _ in ()).throw(TimeoutError("upstream CRM timed out")),
    )
    res = gw.dispatch(TenantRequest("flaky", "idem-t", {"id": "1"}), _token(scopes=("read",)), now_ms=10_000)
    assert res.allowed is False
    assert "timed out" in (res.error or "")

    gw2 = _gateway()
    first = gw2.dispatch(TenantRequest("idp_lookup", "dup-1", {"user_email": "a@b.com"}), _token(), now_ms=10_000)
    second = gw2.dispatch(TenantRequest("idp_lookup", "dup-1", {"user_email": "a@b.com"}), _token(), now_ms=10_001)
    assert first.allowed is True
    assert second.allowed is False
    assert "duplicate" in (second.error or "")


def test_property_accounting_and_eval_beats_naive() -> None:
    gw = _gateway()
    gw.dispatch(TenantRequest("idp_lookup", "p-1", {"user_email": "a@b.com"}), _token(), now_ms=10_000)
    gw.dispatch(TenantRequest("unknown", "p-2", {}), _token(), now_ms=10_000)
    stats = gw.stats()
    assert stats["total"] == stats["allowed"] + stats["denied"] == 2

    summary = run_gateway_eval()
    assert summary["total"] == 12
    assert summary["baseline_correct"] < summary["gated_correct"]
    assert summary["gated_correct"] == 12
    assert pytest.approx(summary["gated_correct"] / summary["total"]) == 1.0
