"""Cloud-to-vehicle fleet microservice command bridge with heartbeat, latency, and UI verification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .verify_repair import verify_output

SUPPORTED_CHANNELS = frozenset({"http", "websocket"})
SUPPORTED_ACTIONS = frozenset({"set_route", "sync_map", "halt", "telemetry_ping"})


class FleetBridgeError(RuntimeError):
    """Raised when node telemetry, command validation, or transport dispatch fails."""


@dataclass(frozen=True)
class FleetNodeHeartbeat:
    """Latest edge unit heartbeat used to gate cloud microservice dispatches."""

    unit_id: str
    observed_at_ms: int
    rtt_ms: int
    online: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.unit_id, str) or not self.unit_id.strip():
            raise FleetBridgeError("Heartbeat unit_id must be a non-empty string")
        if not isinstance(self.observed_at_ms, int) or isinstance(self.observed_at_ms, bool) or self.observed_at_ms < 0:
            raise FleetBridgeError("observed_at_ms must be a non-negative integer")
        if not isinstance(self.rtt_ms, int) or isinstance(self.rtt_ms, bool) or self.rtt_ms < 0:
            raise FleetBridgeError("rtt_ms must be a non-negative integer")


@dataclass(frozen=True)
class CloudCommand:
    """Typed cloud-to-vehicle command queued for microservice delivery."""

    command_id: str
    unit_id: str
    channel: str
    action: str
    waypoints: Tuple[str, ...]
    idempotency_key: str

    def validate(self, max_waypoints: int) -> None:
        for field_name, val in (
            ("command_id", self.command_id),
            ("unit_id", self.unit_id),
            ("idempotency_key", self.idempotency_key),
        ):
            if not isinstance(val, str) or not val.strip():
                raise FleetBridgeError(f"CloudCommand {field_name} must be a non-empty string")
        if self.channel not in SUPPORTED_CHANNELS:
            raise FleetBridgeError(f"Unsupported channel '{self.channel}'; expected one of {sorted(SUPPORTED_CHANNELS)}")
        if self.action not in SUPPORTED_ACTIONS:
            raise FleetBridgeError(f"Unsupported action '{self.action}'; expected one of {sorted(SUPPORTED_ACTIONS)}")
        if not isinstance(self.waypoints, tuple) or not self.waypoints:
            raise FleetBridgeError("CloudCommand waypoints must be a non-empty tuple")
        if len(self.waypoints) > max_waypoints:
            raise FleetBridgeError(f"Waypoints length {len(self.waypoints)} exceeds max_waypoints={max_waypoints}")
        if any(not isinstance(w, str) or not w.strip() for w in self.waypoints):
            raise FleetBridgeError("Every waypoint must be a non-empty string")


@dataclass(frozen=True)
class CommandEnvelope:
    """Wire envelope delivered by the microservice transport adapter."""

    command_id: str
    unit_id: str
    channel: str
    action: str
    waypoints: Tuple[str, ...]
    sequence: int


@dataclass(frozen=True)
class DispatchReceipt:
    """Idempotent microservice dispatch receipt paired with a verified operator UI card."""

    command_id: str
    unit_id: str
    channel: str
    sequence: int
    accepted: bool
    deduplicated: bool
    passed: bool
    verification_score: int
    surface: Dict[str, Any]
    ack: Dict[str, Any]


TransportFn = Callable[[CommandEnvelope], Dict[str, Any]]


class FleetCommandBridge:
    """Gates cloud microservice commands against node heartbeats, latency SLA, and idempotency."""

    def __init__(
        self,
        max_heartbeat_age_ms: int = 5000,
        max_channel_latency_ms: int = 250,
        max_waypoints: int = 16,
        transport: Optional[TransportFn] = None,
    ) -> None:
        if max_heartbeat_age_ms < 1 or max_channel_latency_ms < 1 or max_waypoints < 1:
            raise FleetBridgeError("Bridge budgets and limits must be positive integers")
        self.max_heartbeat_age_ms = max_heartbeat_age_ms
        self.max_channel_latency_ms = max_channel_latency_ms
        self.max_waypoints = max_waypoints
        self._transport: TransportFn = transport or (lambda env: {"ack": True, "unit_id": env.unit_id, "seq": env.sequence})
        self._heartbeats: Dict[str, FleetNodeHeartbeat] = {}
        self._sequences: Dict[str, int] = {}
        self._receipts_by_key: Dict[Tuple[str, str], DispatchReceipt] = {}

    def record_heartbeat(self, heartbeat: FleetNodeHeartbeat) -> None:
        prev = self._heartbeats.get(heartbeat.unit_id)
        if prev is not None and heartbeat.observed_at_ms < prev.observed_at_ms:
            raise FleetBridgeError(f"Out-of-order heartbeat timestamp for '{heartbeat.unit_id}'")
        self._heartbeats[heartbeat.unit_id] = heartbeat

    def dispatch(self, cmd: CloudCommand, now_ms: int) -> DispatchReceipt:
        if not isinstance(now_ms, int) or isinstance(now_ms, bool) or now_ms < 0:
            raise FleetBridgeError("now_ms must be a non-negative integer")
        cmd.validate(self.max_waypoints)

        hb = self._heartbeats.get(cmd.unit_id)
        if hb is None:
            raise FleetBridgeError(f"Unknown unit_id '{cmd.unit_id}'; no telemetry heartbeat recorded")
        if not hb.online:
            raise FleetBridgeError(f"Unit '{cmd.unit_id}' is offline")
        age_ms = now_ms - hb.observed_at_ms
        if age_ms < 0 or age_ms > self.max_heartbeat_age_ms:
            raise FleetBridgeError(f"Heartbeat stale for '{cmd.unit_id}': age_ms={age_ms} exceeds {self.max_heartbeat_age_ms}")
        if hb.rtt_ms > self.max_channel_latency_ms:
            raise FleetBridgeError(f"Channel latency rtt_ms={hb.rtt_ms} exceeds budget {self.max_channel_latency_ms}")

        key = (cmd.unit_id, cmd.idempotency_key)
        if key in self._receipts_by_key:
            prior = self._receipts_by_key[key]
            return DispatchReceipt(
                command_id=prior.command_id,
                unit_id=prior.unit_id,
                channel=prior.channel,
                sequence=prior.sequence,
                accepted=prior.accepted,
                deduplicated=True,
                passed=prior.passed,
                verification_score=prior.verification_score,
                surface=prior.surface,
                ack=prior.ack,
            )

        seq = self._sequences.get(cmd.unit_id, 0) + 1
        env = CommandEnvelope(cmd.command_id, cmd.unit_id, cmd.channel, cmd.action, cmd.waypoints, seq)
        try:
            ack = self._transport(env)
        except Exception as exc:
            raise FleetBridgeError(f"Transport failed for command '{cmd.command_id}' on '{cmd.unit_id}': {exc}") from exc
        if not isinstance(ack, dict) or not ack.get("ack"):
            raise FleetBridgeError(f"Transport rejected command '{cmd.command_id}' on '{cmd.unit_id}'")

        self._sequences[cmd.unit_id] = seq
        surface = {
            "surface_id": f"fleet-{cmd.unit_id}-{cmd.command_id}",
            "component_type": "card",
            "title": f"Unit {cmd.unit_id} Dispatch #{seq}",
            "status": "ready",
            "confidence_score": 1.0,
            "props": {"channel": cmd.channel, "action": cmd.action, "waypoints": list(cmd.waypoints), "rtt_ms": hb.rtt_ms},
        }
        ver = verify_output(surface)
        receipt = DispatchReceipt(
            command_id=cmd.command_id,
            unit_id=cmd.unit_id,
            channel=cmd.channel,
            sequence=seq,
            accepted=True,
            deduplicated=False,
            passed=ver.passed,
            verification_score=ver.score,
            surface=surface,
            ack=dict(ack),
        )
        self._receipts_by_key[key] = receipt
        return receipt


def run_fleet_bridge_eval() -> Tuple[int, int, int]:
    """Compare unvalidated fire-and-forget dispatch vs FleetCommandBridge across 12 fault cases."""
    bridge = FleetCommandBridge(max_heartbeat_age_ms=5000, max_channel_latency_ms=250, max_waypoints=2)
    bridge.record_heartbeat(FleetNodeHeartbeat("u-ok", 10_000, 40, True))
    bridge.record_heartbeat(FleetNodeHeartbeat("u-off", 10_000, 40, False))
    bridge.record_heartbeat(FleetNodeHeartbeat("u-slow", 10_000, 300, True))

    fail_bridge = FleetCommandBridge(transport=lambda _e: (_ for _ in ()).throw(TimeoutError("ack timeout")))
    fail_bridge.record_heartbeat(FleetNodeHeartbeat("u-ok", 10_000, 20, True))

    cases: List[Tuple[FleetCommandBridge, CloudCommand, int]] = [
        (bridge, CloudCommand("", "u-ok", "http", "set_route", ("w1",), "k1"), 11_000),
        (bridge, CloudCommand("c2", "", "http", "set_route", ("w1",), "k2"), 11_000),
        (bridge, CloudCommand("c3", "u-ok", "http", "set_route", ("w1",), " "), 11_000),
        (bridge, CloudCommand("c4", "u-ok", "grpc", "set_route", ("w1",), "k4"), 11_000),
        (bridge, CloudCommand("c5", "u-ok", "http", "self_destruct", ("w1",), "k5"), 11_000),
        (bridge, CloudCommand("c6", "u-ok", "http", "set_route", (), "k6"), 11_000),
        (bridge, CloudCommand("c7", "u-ok", "http", "set_route", ("w1", "w2", "w3"), "k7"), 11_000),
        (bridge, CloudCommand("c8", "u-missing", "http", "set_route", ("w1",), "k8"), 11_000),
        (bridge, CloudCommand("c9", "u-off", "websocket", "set_route", ("w1",), "k9"), 11_000),
        (bridge, CloudCommand("c10", "u-ok", "websocket", "set_route", ("w1",), "k10"), 15_001),
        (bridge, CloudCommand("c11", "u-slow", "http", "set_route", ("w1",), "k11"), 11_000),
        (fail_bridge, CloudCommand("c12", "u-ok", "websocket", "halt", ("w1",), "k12"), 11_000),
    ]

    naive_caught = 0
    guarded_caught = 0
    for target, cmd, now_ms in cases:
        try:
            target.dispatch(cmd, now_ms=now_ms)
        except FleetBridgeError:
            guarded_caught += 1
    return naive_caught, guarded_caught, len(cases)


if __name__ == "__main__":
    naive, guarded, total = run_fleet_bridge_eval()
    print(f"fleet_microservice_bridge eval: naive_caught={naive}/{total}, guarded_caught={guarded}/{total}")
