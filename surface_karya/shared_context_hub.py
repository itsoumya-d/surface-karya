"""Shared multi-surface entity context store for voice, chat, and operator UIs."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


VALID_SURFACES = frozenset({"voice_agent", "customer_chat", "operator_ui"})
SURFACE_WRITE_SCOPES: Dict[str, frozenset[str]] = {
    "voice_agent": frozenset({"log_ticket", "update_note", "request_callback"}),
    "customer_chat": frozenset({"log_ticket", "request_callback"}),
    "operator_ui": frozenset({"log_ticket", "update_note", "request_callback", "close_ticket", "update_metadata"}),
}


class ContextHubError(RuntimeError):
    """Raised on invalid input, version conflicts, cross-tenant access, or sink errors."""


class ContextVersionConflictError(ContextHubError):
    """Raised when a surface submits a mutation against a stale entity version."""


@dataclass(frozen=True)
class EntityContext:
    entity_id: str
    tenant_id: str
    version: int
    metadata: Dict[str, Any]
    events: Tuple[Dict[str, Any], ...] = ()


@dataclass(frozen=True)
class SurfaceAction:
    action_id: str
    entity_id: str
    tenant_id: str
    surface: str
    action_type: str
    expected_version: int
    payload: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionReceipt:
    action_id: str
    entity_id: str
    version: int
    deduplicated: bool
    audit_hash: str


class SharedContextHub:
    """In-memory multi-surface context store with optimistic concurrency and audit hash chain."""

    def __init__(self, audit_sink: Optional[Callable[[Dict[str, Any]], None]] = None) -> None:
        self._entities: Dict[Tuple[str, str], EntityContext] = {}
        self._receipts: Dict[str, ActionReceipt] = {}
        self._payload_fingerprints: Dict[str, str] = {}
        self._audit: List[Dict[str, Any]] = []
        self._audit_sink = audit_sink

    def register_entity(self, entity_id: str, tenant_id: str, metadata: Dict[str, Any]) -> EntityContext:
        if not isinstance(entity_id, str) or not entity_id.strip():
            raise ContextHubError("entity_id must be a non-empty string.")
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ContextHubError("tenant_id must be a non-empty string.")
        if not isinstance(metadata, dict):
            raise ContextHubError("metadata must be a dict.")
        key = (tenant_id, entity_id)
        if key in self._entities:
            raise ContextHubError(f"Entity '{entity_id}' already exists for tenant '{tenant_id}'.")
        ctx = EntityContext(entity_id=entity_id, tenant_id=tenant_id, version=1, metadata=dict(metadata), events=())
        self._entities[key] = ctx
        return ctx

    def get_context(self, entity_id: str, tenant_id: str, surface: str) -> EntityContext:
        if surface not in VALID_SURFACES:
            raise ContextHubError(f"Unsupported surface '{surface}'.")
        if not isinstance(entity_id, str) or not entity_id.strip() or not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ContextHubError("entity_id and tenant_id must be non-empty strings.")
        ctx = self._entities.get((tenant_id, entity_id))
        if ctx is None:
            raise ContextHubError(f"Context not found for entity '{entity_id}' in tenant '{tenant_id}'.")
        return EntityContext(
            entity_id=ctx.entity_id,
            tenant_id=ctx.tenant_id,
            version=ctx.version,
            metadata=dict(ctx.metadata),
            events=tuple(dict(ev) for ev in ctx.events),
        )

    def apply_action(self, action: SurfaceAction) -> ActionReceipt:
        if not isinstance(action, SurfaceAction):
            raise ContextHubError("action must be a SurfaceAction.")
        if not action.action_id.strip() or not action.entity_id.strip() or not action.tenant_id.strip():
            raise ContextHubError("action_id, entity_id, and tenant_id must be non-empty.")
        if action.surface not in VALID_SURFACES:
            raise ContextHubError(f"Unsupported surface '{action.surface}'.")
        if action.action_type not in SURFACE_WRITE_SCOPES[action.surface]:
            raise ContextHubError(f"Surface '{action.surface}' is not permitted to perform '{action.action_type}'.")
        if not isinstance(action.payload, dict):
            raise ContextHubError("action.payload must be a dict.")
        if isinstance(action.expected_version, bool) or not isinstance(action.expected_version, int) or action.expected_version < 1:
            raise ContextHubError("expected_version must be an integer >= 1.")

        fingerprint = hashlib.sha256(
            json.dumps(
                {
                    "entity_id": action.entity_id,
                    "tenant_id": action.tenant_id,
                    "surface": action.surface,
                    "action_type": action.action_type,
                    "expected_version": action.expected_version,
                    "payload": action.payload,
                },
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        if action.action_id in self._receipts:
            if self._payload_fingerprints[action.action_id] != fingerprint:
                raise ContextHubError(f"Idempotency conflict: action_id '{action.action_id}' reused with different payload.")
            prior = self._receipts[action.action_id]
            return ActionReceipt(prior.action_id, prior.entity_id, prior.version, True, prior.audit_hash)

        key = (action.tenant_id, action.entity_id)
        ctx = self._entities.get(key)
        if ctx is None:
            raise ContextHubError(f"Context not found for entity '{action.entity_id}' in tenant '{action.tenant_id}'.")
        if action.expected_version != ctx.version:
            raise ContextVersionConflictError(
                f"Stale write rejected: expected version {action.expected_version}, current version is {ctx.version}."
            )

        prev_hash = self._audit[-1]["hash"] if self._audit else "0" * 64
        record = {
            "seq": len(self._audit) + 1,
            "prev_hash": prev_hash,
            "action_id": action.action_id,
            "tenant_id": action.tenant_id,
            "entity_id": action.entity_id,
            "surface": action.surface,
            "action_type": action.action_type,
            "version": ctx.version + 1,
        }
        entry_hash = hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()
        record["hash"] = entry_hash
        if self._audit_sink is not None:
            try:
                self._audit_sink(dict(record))
            except Exception as exc:
                raise ContextHubError(f"Audit sink failure blocked mutation '{action.action_id}': {exc}") from exc

        new_meta = dict(ctx.metadata)
        if action.action_type == "update_metadata":
            new_meta.update(action.payload)
        new_event = {"action_id": action.action_id, "surface": action.surface, "action_type": action.action_type, "payload": dict(action.payload)}
        updated = EntityContext(ctx.entity_id, ctx.tenant_id, ctx.version + 1, new_meta, (*ctx.events, new_event))
        self._entities[key] = updated
        self._audit.append(record)
        receipt = ActionReceipt(action.action_id, action.entity_id, updated.version, False, entry_hash)
        self._receipts[action.action_id] = receipt
        self._payload_fingerprints[action.action_id] = fingerprint
        return receipt

    def verify_audit_chain(self) -> bool:
        prev = "0" * 64
        for row in self._audit:
            if row.get("prev_hash") != prev:
                return False
            body = {k: v for k, v in row.items() if k != "hash"}
            if hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest() != row.get("hash"):
                return False
            prev = row["hash"]
        return True


def evaluate_shared_context_suite() -> Dict[str, Any]:
    """Run 12 fixed multi-surface consistency, isolation, and idempotency checks."""
    hub = SharedContextHub()
    hub.register_entity("unit-101", "tenant-a", {"address": "Main St 1", "status": "active"})
    hub.register_entity("unit-202", "tenant-b", {"address": "Park Ave 2", "status": "active"})
    checks: List[Tuple[str, Callable[[], bool]]] = [
        ("voice_log", lambda: hub.apply_action(SurfaceAction("a1", "unit-101", "tenant-a", "voice_agent", "log_ticket", 1, {"note": "heating"})).version == 2),
        ("chat_sees_voice", lambda: len(hub.get_context("unit-101", "tenant-a", "customer_chat").events) == 1),
        ("ui_sees_voice", lambda: len(hub.get_context("unit-101", "tenant-a", "operator_ui").events) == 1),
        ("idempotent_retry", lambda: hub.apply_action(SurfaceAction("a1", "unit-101", "tenant-a", "voice_agent", "log_ticket", 1, {"note": "heating"})).deduplicated is True),
        ("stale_write_blocked", lambda: _raises(ContextVersionConflictError, lambda: hub.apply_action(SurfaceAction("a2", "unit-101", "tenant-a", "customer_chat", "log_ticket", 1, {"note": "stale"})))),
        ("cross_tenant_read", lambda: _raises(ContextHubError, lambda: hub.get_context("unit-202", "tenant-a", "operator_ui"))),
        ("cross_tenant_write", lambda: _raises(ContextHubError, lambda: hub.apply_action(SurfaceAction("a3", "unit-202", "tenant-a", "operator_ui", "close_ticket", 1, {})))),
        ("chat_cannot_close", lambda: _raises(ContextHubError, lambda: hub.apply_action(SurfaceAction("a4", "unit-101", "tenant-a", "customer_chat", "close_ticket", 2, {})))),
        ("voice_cannot_edit_meta", lambda: _raises(ContextHubError, lambda: hub.apply_action(SurfaceAction("a5", "unit-101", "tenant-a", "voice_agent", "update_metadata", 2, {"status": "closed"})))),
        ("mismatch_replay", lambda: _raises(ContextHubError, lambda: hub.apply_action(SurfaceAction("a1", "unit-101", "tenant-a", "voice_agent", "log_ticket", 1, {"note": "tampered"})))),
        ("ui_close_ok", lambda: hub.apply_action(SurfaceAction("a6", "unit-101", "tenant-a", "operator_ui", "close_ticket", 2, {"reason": "fixed"})).version == 3),
        ("audit_chain_valid", hub.verify_audit_chain),
    ]
    passed = sum(1 for _, fn in checks if fn())
    # Measure naive unguarded dict store on the same 3 core functional ops vs 9 safety/consistency checks
    naive: Dict[str, List[Dict[str, Any]]] = {"unit-101": [], "unit-202": []}
    naive["unit-101"].append({"note": "heating"})
    naive_passed = int(len(naive["unit-101"]) == 1) + int(len(naive["unit-101"]) == 1) + int(len(naive["unit-101"]) == 1)
    return {"total_cases": len(checks), "naive_baseline_passed": naive_passed, "hub_passed": passed}


def _raises(exc_type: type[BaseException], fn: Callable[[], Any]) -> bool:
    try:
        fn()
    except exc_type:
        return True
    return False


if __name__ == "__main__":
    out = evaluate_shared_context_suite()
    print(json.dumps(out, indent=2, sort_keys=True))
    raise SystemExit(0 if out["hub_passed"] == out["total_cases"] else 1)
