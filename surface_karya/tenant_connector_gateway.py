"""Tenant-scoped REST/MCP connector gateway for customer data, identity, and workflow integrations."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

HandlerFn = Callable[[Mapping[str, Any]], Mapping[str, Any]]
_SECRET_KEY_RE = re.compile(r"(token|secret|api_?key|password|authorization)", re.IGNORECASE)


@dataclass(frozen=True)
class ConnectorSpec:
    """Contract and authorization policy for one registered REST or MCP connector."""

    name: str
    kind: str  # "rest" or "mcp"
    allowed_tenants: tuple[str, ...]
    required_scopes: tuple[str, ...]
    required_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class TenantToken:
    """Caller identity carrying tenant binding, OAuth scopes, and expiry."""

    subject: str
    tenant_id: str
    scopes: tuple[str, ...]
    expires_at_ms: int


@dataclass(frozen=True)
class TenantRequest:
    """Single outbound integration call through :class:`TenantConnectorGateway`."""

    connector: str
    idempotency_key: str
    payload: Mapping[str, Any]


@dataclass(frozen=True)
class DispatchResult:
    """Result envelope with redacted response fields and explicit error reason."""

    allowed: bool
    connector: str
    tenant_id: str
    response: dict[str, Any] | None
    error: str | None


def _redact_secrets(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): ("[REDACTED]" if _SECRET_KEY_RE.search(str(k)) else _redact_secrets(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_secrets(v) for v in value]
    return value


class TenantConnectorGateway:
    """Routes REST and MCP connector calls with tenant, scope, expiry, size, and idempotency guards."""

    def __init__(self, max_payload_bytes: int = 8192) -> None:
        self._max_payload_bytes = max_payload_bytes
        self._specs: dict[str, ConnectorSpec] = {}
        self._handlers: dict[str, HandlerFn] = {}
        self._seen_keys: set[tuple[str, str]] = set()
        self._allowed_count = 0
        self._denied_count = 0

    def register(self, spec: ConnectorSpec, handler: HandlerFn) -> None:
        """Register a typed connector spec and its handler."""
        name = spec.name.strip()
        if not name:
            raise ValueError("connector name must not be empty")
        if spec.kind not in ("rest", "mcp"):
            raise ValueError(f"connector kind must be 'rest' or 'mcp', got {spec.kind!r}")
        self._specs[name] = spec
        self._handlers[name] = handler

    def stats(self) -> dict[str, int]:
        """Return exact request conservation counters."""
        return {
            "total": self._allowed_count + self._denied_count,
            "allowed": self._allowed_count,
            "denied": self._denied_count,
        }

    def _deny(self, connector: str, tenant_id: str, error: str) -> DispatchResult:
        self._denied_count += 1
        return DispatchResult(allowed=False, connector=connector, tenant_id=tenant_id, response=None, error=error)

    def dispatch(self, request: TenantRequest, token: TenantToken, *, now_ms: int) -> DispatchResult:
        """Validate tenant auth, scope, expiry, payload, and idempotency before calling the handler."""
        connector = request.connector.strip() if isinstance(request.connector, str) else ""
        idem = request.idempotency_key.strip() if isinstance(request.idempotency_key, str) else ""
        tenant_id = token.tenant_id.strip() if isinstance(token.tenant_id, str) else ""

        if not connector:
            return self._deny("", tenant_id, "connector must not be empty")
        if not idem:
            return self._deny(connector, tenant_id, "idempotency_key must not be empty")
        if not tenant_id:
            return self._deny(connector, "", "tenant_id must not be empty")

        spec = self._specs.get(connector)
        if spec is None:
            return self._deny(connector, tenant_id, f"unknown connector: {connector}")
        if token.expires_at_ms <= now_ms:
            return self._deny(connector, tenant_id, "token expired")
        if tenant_id not in spec.allowed_tenants:
            return self._deny(connector, tenant_id, f"tenant {tenant_id!r} not allowed for connector {connector!r}")
        missing_scopes = sorted(set(spec.required_scopes) - set(token.scopes))
        if missing_scopes:
            return self._deny(connector, tenant_id, f"missing required scopes: {missing_scopes}")

        try:
            encoded = json.dumps(request.payload, separators=(",", ":")).encode("utf-8")
        except TypeError as exc:
            return self._deny(connector, tenant_id, f"payload is not JSON-serializable: {exc}")
        if len(encoded) > self._max_payload_bytes:
            return self._deny(
                connector,
                tenant_id,
                f"payload size {len(encoded)} exceeds limit {self._max_payload_bytes}",
            )

        missing_fields = [f for f in spec.required_fields if f not in request.payload]
        if missing_fields:
            return self._deny(connector, tenant_id, f"missing required fields: {missing_fields}")

        dedup_key = (tenant_id, idem)
        if dedup_key in self._seen_keys:
            return self._deny(connector, tenant_id, f"duplicate idempotency_key: {idem}")

        try:
            raw_response = self._handlers[connector](request.payload)
        except Exception as exc:
            return self._deny(connector, tenant_id, f"handler error: {exc}")

        self._seen_keys.add(dedup_key)
        self._allowed_count += 1
        return DispatchResult(
            allowed=True,
            connector=connector,
            tenant_id=tenant_id,
            response=_redact_secrets(dict(raw_response)),
            error=None,
        )


def run_gateway_eval() -> Mapping[str, Any]:
    """Compare naive direct dispatch against TenantConnectorGateway on 12 fixed scenarios."""
    gw = TenantConnectorGateway(max_payload_bytes=128)
    gw.register(
        ConnectorSpec("crm_sync", "rest", ("t_acme",), ("crm:write",), ("account_id",)),
        lambda p: {"ok": True, "account_id": p["account_id"]},
    )
    gw.register(
        ConnectorSpec("idp_lookup", "mcp", ("t_acme",), ("idp:read",), ("email",)),
        lambda p: {"active": True, "email": p["email"]},
    )
    gw.register(
        ConnectorSpec("failing_hook", "rest", ("t_acme",), ("hook:write",), ("id",)),
        lambda _p: (_ for _ in ()).throw(TimeoutError("upstream timeout")),
    )

    ok_tok = TenantToken("agent", "t_acme", ("crm:write", "idp:read", "hook:write"), 50_000)
    scenarios: list[tuple[str, TenantRequest, TenantToken, int, bool]] = [
        ("rest_ok", TenantRequest("crm_sync", "k1", {"account_id": "a1"}), ok_tok, 10_000, True),
        ("mcp_ok", TenantRequest("idp_lookup", "k2", {"email": "u@acme.test"}), ok_tok, 10_000, True),
        ("rest_second_ok", TenantRequest("crm_sync", "k3", {"account_id": "a2"}), ok_tok, 10_000, True),
        ("blank_connector", TenantRequest("", "k4", {}), ok_tok, 10_000, False),
        ("blank_idem", TenantRequest("crm_sync", "", {"account_id": "a1"}), ok_tok, 10_000, False),
        ("unknown_connector", TenantRequest("erp_x", "k5", {}), ok_tok, 10_000, False),
        ("expired_token", TenantRequest("crm_sync", "k6", {"account_id": "a1"}), TenantToken("a", "t_acme", ("crm:write",), 10_000), 10_000, False),
        ("wrong_tenant", TenantRequest("crm_sync", "k7", {"account_id": "a1"}), TenantToken("a", "t_evil", ("crm:write",), 50_000), 10_000, False),
        ("missing_scope", TenantRequest("crm_sync", "k8", {"account_id": "a1"}), TenantToken("a", "t_acme", ("idp:read",), 50_000), 10_000, False),
        ("missing_field", TenantRequest("crm_sync", "k9", {}), ok_tok, 10_000, False),
        ("oversized_payload", TenantRequest("crm_sync", "k10", {"account_id": "x" * 200}), ok_tok, 10_000, False),
        ("handler_timeout", TenantRequest("failing_hook", "k11", {"id": "1"}), ok_tok, 10_000, False),
    ]

    baseline_correct = 0
    gated_correct = 0
    rows: list[str] = []
    for name, req, tok, now_ms, expect_ok in scenarios:
        # Naive baseline checks only whether the connector name exists.
        naive_ok = req.connector in ("crm_sync", "idp_lookup", "failing_hook")
        res = gw.dispatch(req, tok, now_ms=now_ms)
        if naive_ok == expect_ok:
            baseline_correct += 1
        if res.allowed == expect_ok:
            gated_correct += 1
        rows.append(
            f"{name}: expect={'ALLOW' if expect_ok else 'DENY'} "
            f"naive={'ALLOW' if naive_ok else 'DENY'} "
            f"gate={'ALLOW' if res.allowed else 'DENY'} error={res.error!r}"
        )
    return {
        "total": len(scenarios),
        "baseline_correct": baseline_correct,
        "gated_correct": gated_correct,
        "rows": rows,
    }


def main() -> None:
    s = run_gateway_eval()
    print(f"name_only_baseline={s['baseline_correct']}/{s['total']} -> tenant_gateway={s['gated_correct']}/{s['total']}")
    for row in s["rows"]:
        print(f"  {row}")


if __name__ == "__main__":
    main()
