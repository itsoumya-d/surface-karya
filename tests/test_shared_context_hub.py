import pytest

from surface_karya.shared_context_hub import (
    ContextHubError,
    ContextVersionConflictError,
    SharedContextHub,
    SurfaceAction,
    evaluate_shared_context_suite,
)


def test_normal_cross_surface_context_sync() -> None:
    hub = SharedContextHub()
    hub.register_entity("p-1", "t-1", {"city": "Dusseldorf"})
    r1 = hub.apply_action(SurfaceAction("act-1", "p-1", "t-1", "voice_agent", "log_ticket", 1, {"issue": "heating"}))
    assert r1.version == 2 and not r1.deduplicated
    chat_view = hub.get_context("p-1", "t-1", "customer_chat")
    ui_view = hub.get_context("p-1", "t-1", "operator_ui")
    assert chat_view.version == 2 and ui_view.version == 2
    assert chat_view.events[0]["action_id"] == "act-1"
    r2 = hub.apply_action(SurfaceAction("act-2", "p-1", "t-1", "operator_ui", "close_ticket", 2, {"done": True}))
    assert r2.version == 3 and hub.verify_audit_chain()


def test_empty_inputs_rejected() -> None:
    hub = SharedContextHub()
    with pytest.raises(ContextHubError):
        hub.register_entity("", "t-1", {})
    with pytest.raises(ContextHubError):
        hub.register_entity("p-1", "   ", {})
    with pytest.raises(ContextHubError):
        hub.get_context("", "t-1", "voice_agent")
    with pytest.raises(ContextHubError):
        hub.apply_action(SurfaceAction("", "p-1", "t-1", "voice_agent", "log_ticket", 1, {}))


def test_malformed_surface_action_and_metadata_rejected() -> None:
    hub = SharedContextHub()
    hub.register_entity("p-1", "t-1", {"k": "v"})
    with pytest.raises(ContextHubError, match="Unsupported surface"):
        hub.get_context("p-1", "t-1", "unknown_surface")
    with pytest.raises(ContextHubError, match="not permitted"):
        hub.apply_action(SurfaceAction("x1", "p-1", "t-1", "customer_chat", "close_ticket", 1, {}))
    with pytest.raises(ContextHubError, match="expected_version"):
        hub.apply_action(SurfaceAction("x2", "p-1", "t-1", "voice_agent", "log_ticket", 0, {}))
    with pytest.raises(ContextHubError, match="already exists"):
        hub.register_entity("p-1", "t-1", {})


def test_boundary_idempotency_and_stale_version_conflict() -> None:
    hub = SharedContextHub()
    hub.register_entity("p-1", "t-1", {})
    a = SurfaceAction("same-id", "p-1", "t-1", "voice_agent", "log_ticket", 1, {"note": "leak"})
    first = hub.apply_action(a)
    retry = hub.apply_action(a)
    assert retry.deduplicated is True and retry.version == first.version
    with pytest.raises(ContextHubError, match="Idempotency conflict"):
        hub.apply_action(SurfaceAction("same-id", "p-1", "t-1", "voice_agent", "log_ticket", 1, {"note": "other"}))
    with pytest.raises(ContextVersionConflictError, match="Stale write rejected"):
        hub.apply_action(SurfaceAction("stale-id", "p-1", "t-1", "customer_chat", "log_ticket", 1, {"note": "old"}))


def test_dependency_audit_sink_failure_rolls_back_mutation() -> None:
    def broken_sink(_: dict) -> None:
        raise OSError("sink unavailable")

    hub = SharedContextHub(audit_sink=broken_sink)
    hub.register_entity("p-1", "t-1", {})
    with pytest.raises(ContextHubError, match="Audit sink failure"):
        hub.apply_action(SurfaceAction("a1", "p-1", "t-1", "voice_agent", "log_ticket", 1, {"note": "x"}))
    ctx = hub.get_context("p-1", "t-1", "operator_ui")
    assert ctx.version == 1 and ctx.events == ()


def test_property_tenant_isolation_and_audit_tamper_detection() -> None:
    hub = SharedContextHub()
    hub.register_entity("p-a", "tenant-a", {"secret": "alpha"})
    hub.register_entity("p-b", "tenant-b", {"secret": "beta"})
    hub.apply_action(SurfaceAction("a1", "p-a", "tenant-a", "voice_agent", "log_ticket", 1, {"n": 1}))
    with pytest.raises(ContextHubError, match="Context not found"):
        hub.get_context("p-b", "tenant-a", "operator_ui")
    assert hub.verify_audit_chain() is True
    hub._audit[0]["action_type"] = "tampered"
    assert hub.verify_audit_chain() is False


def test_fixed_12_case_eval_suite() -> None:
    stats = evaluate_shared_context_suite()
    assert stats["total_cases"] == 12
    assert stats["naive_baseline_passed"] < stats["hub_passed"]
    assert stats["hub_passed"] == 12
