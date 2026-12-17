import pytest

from surface_karya.logistics_automation import (
    AutomationPolicy,
    LogisticsAutomationError,
    WarehouseSignalGuard,
    WarehouseTelemetryEvent,
    run_logistics_automation_eval,
)


def _healthy_event(eid: str = "ev-1", now: int = 10_000) -> WarehouseTelemetryEvent:
    return WarehouseTelemetryEvent(
        event_id=eid,
        warehouse_id="WH-MUC-01",
        shipment_id="SHP-901",
        reported_at_sec=now - 10,
        last_heartbeat_sec=now - 5,
        weight_grams=1500,
        item_count=2,
        sku="BOX-M",
    )


def test_normal_dispatch_and_12_case_benchmark() -> None:
    guard = WarehouseSignalGuard(AutomationPolicy(max_queue_size=4))
    out = guard.process_event(_healthy_event(), now_sec=10_000)
    assert out.status == "DISPATCHED"
    assert out.dispatched is True
    assert out.surface_score == 100.0

    naive, guarded, total = run_logistics_automation_eval()
    assert total == 12
    assert naive == 4
    assert guarded == 12


def test_empty_inputs_rejected() -> None:
    guard = WarehouseSignalGuard()
    with pytest.raises(LogisticsAutomationError, match="event_id"):
        guard.process_event(_healthy_event(eid="  "), now_sec=10_000)
    with pytest.raises(LogisticsAutomationError, match="at least one case"):
        run_logistics_automation_eval([])


def test_malformed_and_garbage_telemetry_quarantined() -> None:
    guard = WarehouseSignalGuard()
    neg_weight = WarehouseTelemetryEvent("g-1", "WH-1", "SHP-1", 9990, 9995, -50, 1, "SKU-1")
    out_neg = guard.process_event(neg_weight, now_sec=10_000)
    assert out_neg.status == "QUARANTINED" and out_neg.alert_code == "GARBAGE_PAYLOAD"

    future_ts = WarehouseTelemetryEvent("g-2", "WH-1", "SHP-2", 10_500, 10_000, 500, 1, "SKU-1")
    out_future = guard.process_event(future_ts, now_sec=10_000)
    assert out_future.status == "QUARANTINED" and out_future.alert_code == "GARBAGE_PAYLOAD"

    with pytest.raises(LogisticsAutomationError, match="max_queue_size"):
        WarehouseSignalGuard(AutomationPolicy(max_queue_size=0))


def test_boundary_silent_late_and_bounded_queue_alerts() -> None:
    guard = WarehouseSignalGuard(AutomationPolicy(max_silence_sec=300, max_staleness_sec=120, max_queue_size=2))
    # Exactly at silence and staleness limits -> still accepted.
    at_limit = WarehouseTelemetryEvent("b-1", "WH-1", "SHP-1", 9880, 9700, 500, 1, "SKU-1")
    assert guard.process_event(at_limit, now_sec=10_000).status == "DISPATCHED"

    silent = WarehouseTelemetryEvent("b-2", "WH-1", "SHP-2", 9990, 9699, 500, 1, "SKU-1")
    out_silent = guard.process_event(silent, now_sec=10_000)
    assert out_silent.status == "QUARANTINED" and out_silent.alert_code == "SILENT_WAREHOUSE"

    late = WarehouseTelemetryEvent("b-3", "WH-1", "SHP-3", 9879, 9995, 500, 1, "SKU-1")
    out_late = guard.process_event(late, now_sec=10_000)
    assert out_late.status == "QUARANTINED" and out_late.alert_code == "STALE_SIGNAL"

    assert guard.process_event(_healthy_event("b-4"), now_sec=10_000).status == "DISPATCHED"
    full = guard.process_event(_healthy_event("b-5"), now_sec=10_000)
    assert full.status == "QUEUE_FULL" and full.alert_code == "BOUNDED_QUEUE_FULL"


def test_dispatcher_failure_timeout_and_secret_redaction() -> None:
    guard = WarehouseSignalGuard()

    def failing_dispatch(_ev: WarehouseTelemetryEvent) -> None:
        raise TimeoutError("SQS webhook timeout url=https://q.internal?token=secret999 Bearer abcdef123")

    with pytest.raises(LogisticsAutomationError, match=r"\[REDACTED\]") as exc_info:
        guard.process_event(_healthy_event("d-1"), now_sec=10_000, dispatch_fn=failing_dispatch)
    assert "secret999" not in str(exc_info.value)
    assert "abcdef123" not in str(exc_info.value)


def test_invariant_bounded_queue_and_idempotent_duplicate() -> None:
    guard = WarehouseSignalGuard(AutomationPolicy(max_queue_size=2))
    calls = 0

    def counting_dispatch(_ev: WarehouseTelemetryEvent) -> None:
        nonlocal calls
        calls += 1

    first = guard.process_event(_healthy_event("dup-1"), now_sec=10_000, dispatch_fn=counting_dispatch)
    dup = guard.process_event(_healthy_event("dup-1"), now_sec=10_001, dispatch_fn=counting_dispatch)
    assert first.dispatched is True and dup.duplicate is True and dup.status == "DUPLICATE"
    assert calls == 1

    for idx in range(5):
        guard.process_event(_healthy_event(f"cap-{idx}"), now_sec=10_000)
    assert guard.queue_depth <= guard.policy.max_queue_size
