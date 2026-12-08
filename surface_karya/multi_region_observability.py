"""Multi-region observability disaster recovery and multi-channel incident recall."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
from typing import Any, Callable, Dict, List, Sequence


class ObservabilityDrError(ValueError):
    """Raised when multi-region observability configuration or signals are invalid."""


class AllRegionsUnavailableError(RuntimeError):
    """Raised when every configured observability region fails or violates lag budgets."""


class ChannelKind(str, Enum):
    SERVER_SIDE = "server_side"
    CLIENT_SIDE = "client_side"
    USER_FEEDBACK = "user_feedback"


@dataclass(frozen=True)
class RegionSink:
    """Single regional log/telemetry sink with replication lag budget and priority."""

    region: str
    priority: int
    max_replication_lag_ms: int = 500
    observed_lag_ms: int = 0
    healthy: bool = True

    def __post_init__(self) -> None:
        if not self.region or not self.region.strip():
            raise ObservabilityDrError("RegionSink region must be non-empty")
        if self.priority < 1:
            raise ObservabilityDrError("RegionSink priority must be >= 1")
        if self.max_replication_lag_ms < 0 or self.observed_lag_ms < 0:
            raise ObservabilityDrError("RegionSink max_replication_lag_ms and observed_lag_ms must be >= 0")

    def is_eligible(self) -> bool:
        return self.healthy and self.observed_lag_ms <= self.max_replication_lag_ms


@dataclass(frozen=True)
class ObservabilitySignal:
    """Normalized anomaly signal from server, client, or user feedback channels."""

    signal_id: str
    channel: ChannelKind
    service: str
    severity: float
    timestamp_ms: int
    payload: Dict[str, Any]

    def __post_init__(self) -> None:
        if not self.signal_id or not self.signal_id.strip():
            raise ObservabilityDrError("ObservabilitySignal signal_id must be non-empty")
        if not isinstance(self.channel, ChannelKind):
            raise ObservabilityDrError(f"Unsupported signal channel: {self.channel}")
        if not self.service or not self.service.strip():
            raise ObservabilityDrError("ObservabilitySignal service must be non-empty")
        if not (0.0 <= self.severity <= 1.0):
            raise ObservabilityDrError("ObservabilitySignal severity must be between 0.0 and 1.0")
        if self.timestamp_ms < 0:
            raise ObservabilityDrError("ObservabilitySignal timestamp_ms must be >= 0")


@dataclass(frozen=True)
class DispatchReceipt:
    """Deterministic delivery outcome returned for each signal dispatch or replay."""

    signal_id: str
    region: str
    failed_over: bool
    duplicate: bool
    receipt_ref: str
    digest: str


@dataclass(frozen=True)
class IncidentRecallVerdict:
    """Multi-channel incident corroboration summary across server, client, and user signals."""

    service: str
    corroborated_channels: int
    channels: List[str]
    max_severity: float
    incident_triggered: bool


WriterFn = Callable[[str, ObservabilitySignal], str]


class MultiRegionDrRouter:
    """Routes observability signals across prioritized regions with idempotent failover."""

    def __init__(self, sinks: Sequence[RegionSink], min_corroborated_channels: int = 2) -> None:
        if not sinks:
            raise ObservabilityDrError("At least one region sink is required")
        if min_corroborated_channels < 1 or min_corroborated_channels > 3:
            raise ObservabilityDrError("min_corroborated_channels must be in [1, 3]")
        if len({s.region for s in sinks}) != len(sinks):
            raise ObservabilityDrError("Duplicate region names are not permitted")
        self._sinks = sorted(sinks, key=lambda s: s.priority)
        self._min_channels = min_corroborated_channels
        self._receipts: Dict[str, DispatchReceipt] = {}

    @property
    def dispatched_count(self) -> int:
        return len(self._receipts)

    def dispatch_signal(self, signal: ObservabilitySignal, writer: WriterFn) -> DispatchReceipt:
        """Deliver signal to highest-priority eligible region; fail over deterministically."""
        digest = hashlib.sha256(
            json.dumps(
                {"id": signal.signal_id, "ch": signal.channel.value, "svc": signal.service,
                 "sev": signal.severity, "ts": signal.timestamp_ms},
                sort_keys=True,
            ).encode()
        ).hexdigest()

        existing = self._receipts.get(signal.signal_id)
        if existing is not None:
            if existing.digest != digest:
                raise ObservabilityDrError(f"signal_id '{signal.signal_id}' replayed with mismatched payload")
            return DispatchReceipt(
                existing.signal_id, existing.region, existing.failed_over, True, existing.receipt_ref, existing.digest
            )

        errors: List[str] = []
        primary_region = self._sinks[0].region
        for sink in self._sinks:
            if not sink.is_eligible():
                errors.append(f"{sink.region}(ineligible: healthy={sink.healthy}, lag={sink.observed_lag_ms})")
                continue
            try:
                ref = writer(sink.region, signal)
                receipt = DispatchReceipt(
                    signal.signal_id, sink.region, sink.region != primary_region, False, ref, digest
                )
                self._receipts[signal.signal_id] = receipt
                return receipt
            except Exception as exc:
                errors.append(f"{sink.region}({type(exc).__name__}: {exc})")

        raise AllRegionsUnavailableError(
            f"All {len(self._sinks)} observability regions failed for signal '{signal.signal_id}': " + "; ".join(errors)
        )

    def fuse_multi_channel_incident(
        self, service: str, signals: Sequence[ObservabilitySignal]
    ) -> IncidentRecallVerdict:
        """Aggregate correlated anomalies for a service across server, client, and user channels."""
        if not service or not service.strip():
            raise ObservabilityDrError("service must be non-empty")
        if not signals:
            raise ObservabilityDrError("signals must contain at least one ObservabilitySignal")
        matched = [s for s in signals if s.service == service]
        channels = sorted({s.channel.value for s in matched})
        return IncidentRecallVerdict(
            service=service,
            corroborated_channels=len(channels),
            channels=channels,
            max_severity=max((s.severity for s in matched), default=0.0),
            incident_triggered=len(channels) >= self._min_channels,
        )


def run_multi_region_dr_eval() -> Dict[str, Any]:
    """Compare single-region unguarded baseline vs MultiRegionDrRouter over 12 fixed cases."""
    ok = [RegionSink("sg-primary", 1, 250, 10), RegionSink("ap-standby", 2, 250, 20)]
    lag = [RegionSink("sg-primary", 1, 250, 400), RegionSink("ap-standby", 2, 250, 20)]
    cases = [
        ("c01", ok, False, False, False, 2, "sg-primary"),
        ("c02", ok, True, False, False, 2, "ap-standby"),
        ("c03", lag, False, False, False, 2, "ap-standby"),
        ("c04", ok, False, True, False, 2, "sg-primary"),
        ("c05", ok, True, False, True, 2, "ERR"),
        ("c06", ok, False, False, False, 2, "TRIGGERED"),
        ("c07", ok, False, False, False, 2, "TRIGGERED"),
        ("c08", ok, False, False, False, 1, "QUIET"),
        ("c09", ok, False, False, False, 3, "TRIGGERED"),
        ("c10", [RegionSink("sg-primary", 1, 250, 250), RegionSink("ap-standby", 2, 250, 10)], False, False, False, 2, "sg-primary"),
        ("c11", [], False, False, False, 2, "ERR"),
        ("c12", lag, False, True, False, 2, "ap-standby"),
    ]
    passed = baseline = 0
    for cid, sinks, fail_p, replay, fail_all, n_ch, expected in cases:
        if not fail_p and not fail_all and not replay and expected in ("sg-primary", "TRIGGERED", "QUIET"):
            baseline += 1
        try:
            router = MultiRegionDrRouter(sinks)
            if expected in ("TRIGGERED", "QUIET"):
                chs = [ChannelKind.SERVER_SIDE, ChannelKind.CLIENT_SIDE, ChannelKind.USER_FEEDBACK][:n_ch]
                sigs = [ObservabilitySignal(f"{cid}-{i}", c, "svc", 0.9, 1000 + i, {}) for i, c in enumerate(chs)]
                got = "TRIGGERED" if router.fuse_multi_channel_incident("svc", sigs).incident_triggered else "QUIET"
            else:
                sig = ObservabilitySignal(cid, ChannelKind.SERVER_SIDE, "svc", 0.9, 1000, {})
                def w(r: str, s: ObservabilitySignal) -> str:
                    if fail_all or (fail_p and r == "sg-primary"):
                        raise TimeoutError("down")
                    return r
                rec = router.dispatch_signal(sig, w)
                if replay:
                    rec = router.dispatch_signal(sig, w)
                got = rec.region
            if got == expected:
                passed += 1
        except (ObservabilityDrError, AllRegionsUnavailableError):
            if expected == "ERR":
                passed += 1
    return {"baseline_passed": baseline, "passed": passed, "total": len(cases)}


if __name__ == "__main__":
    print(json.dumps(run_multi_region_dr_eval()))
