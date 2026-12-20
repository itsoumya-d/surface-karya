"""Tests for cloud-to-vehicle fleet microservice command bridge."""

import pytest

from surface_karya.fleet_microservice_bridge import (
    CloudCommand,
    FleetBridgeError,
    FleetCommandBridge,
    FleetNodeHeartbeat,
    run_fleet_bridge_eval,
)


def _healthy_bridge(max_age_ms: int = 5000, max_latency_ms: int = 250) -> FleetCommandBridge:
    bridge = FleetCommandBridge(
        max_heartbeat_age_ms=max_age_ms,
        max_channel_latency_ms=max_latency_ms,
        transport=lambda env: {"ack": True, "unit_id": env.unit_id, "seq": env.sequence, "channel": env.channel},
    )
    bridge.record_heartbeat(
        FleetNodeHeartbeat(unit_id="unit-01", observed_at_ms=10_000, rtt_ms=42, online=True)
    )
    return bridge


def test_normal_cloud_to_unit_routing_dispatch_and_verify() -> None:
    bridge = _healthy_bridge()
    cmd = CloudCommand(
        command_id="cmd-1",
        unit_id="unit-01",
        channel="websocket",
        action="set_route",
        waypoints=("wp-alpha", "wp-beta"),
        idempotency_key="idem-route-1",
    )
    receipt = bridge.dispatch(cmd, now_ms=12_000)
    assert receipt.accepted is True
    assert receipt.deduplicated is False
    assert receipt.sequence == 1
    assert receipt.passed is True
    assert receipt.surface["component_type"] == "card"


def test_empty_unit_id_and_empty_waypoints_rejected() -> None:
    bridge = _healthy_bridge()
    with pytest.raises(FleetBridgeError, match="unit_id"):
        bridge.dispatch(CloudCommand("c1", "  ", "http", "set_route", ("wp-1",), "k1"), now_ms=10_500)
    with pytest.raises(FleetBridgeError, match="waypoints"):
        bridge.dispatch(CloudCommand("c2", "unit-01", "http", "set_route", (), "k2"), now_ms=10_500)


def test_malformed_channel_or_negative_latency_rejected() -> None:
    bridge = _healthy_bridge()
    with pytest.raises(FleetBridgeError, match="channel"):
        bridge.dispatch(CloudCommand("c1", "unit-01", "ftp", "set_route", ("wp-1",), "k1"), now_ms=10_500)
    with pytest.raises(FleetBridgeError, match="rtt_ms"):
        bridge.record_heartbeat(FleetNodeHeartbeat(unit_id="unit-02", observed_at_ms=10_000, rtt_ms=-5, online=True))


def test_boundary_heartbeat_age_and_latency_budget_exact_limits() -> None:
    bridge = _healthy_bridge(max_age_ms=5000, max_latency_ms=250)
    bridge.record_heartbeat(FleetNodeHeartbeat("unit-edge", observed_at_ms=10_000, rtt_ms=250, online=True))
    ok = bridge.dispatch(CloudCommand("c-ok", "unit-edge", "websocket", "sync_map", ("tile-1",), "k-ok"), now_ms=15_000)
    assert ok.accepted is True
    with pytest.raises(FleetBridgeError, match="stale"):
        bridge.dispatch(CloudCommand("c-stale", "unit-edge", "websocket", "sync_map", ("tile-1",), "k-stale"), now_ms=15_001)
    bridge.record_heartbeat(FleetNodeHeartbeat("unit-slow", observed_at_ms=15_000, rtt_ms=251, online=True))
    with pytest.raises(FleetBridgeError, match="latency"):
        bridge.dispatch(CloudCommand("c-slow", "unit-slow", "http", "sync_map", ("tile-1",), "k-slow"), now_ms=15_000)


def test_failing_transport_timeout_dependency_wraps_context() -> None:
    def broken_transport(_env):
        raise TimeoutError("websocket frame ack timeout after 250ms")

    bridge = FleetCommandBridge(transport=broken_transport)
    bridge.record_heartbeat(FleetNodeHeartbeat("unit-01", observed_at_ms=10_000, rtt_ms=30, online=True))
    with pytest.raises(FleetBridgeError, match="cmd-timeout.*unit-01"):
        bridge.dispatch(CloudCommand("cmd-timeout", "unit-01", "websocket", "set_route", ("wp-1",), "k-t"), now_ms=10_500)


def test_invariant_command_idempotency_and_sequence_conservation() -> None:
    bridge = _healthy_bridge()
    cmds = [
        CloudCommand("c1", "unit-01", "websocket", "set_route", ("wp-1",), "same-key"),
        CloudCommand("c2", "unit-01", "websocket", "set_route", ("wp-1",), "same-key"),
        CloudCommand("c3", "unit-01", "http", "halt", ("stop-zone",), "unique-key"),
    ]
    receipts = [bridge.dispatch(c, now_ms=10_200) for c in cmds]
    accepted_count = sum(1 for r in receipts if not r.deduplicated)
    deduped_count = sum(1 for r in receipts if r.deduplicated)
    assert accepted_count + deduped_count == len(cmds)
    assert [r.sequence for r in receipts] == [1, 1, 2]


def test_12_case_fixed_fleet_bridge_eval_before_and_after() -> None:
    naive_caught, guarded_caught, total = run_fleet_bridge_eval()
    assert total == 12
    assert naive_caught == 0
    assert guarded_caught == 12
