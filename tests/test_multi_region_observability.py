"""Tests for multi-region observability disaster recovery and multi-channel incident recall."""
import random
import pytest

from surface_karya.multi_region_observability import (
    AllRegionsUnavailableError, ChannelKind, MultiRegionDrRouter,
    ObservabilityDrError, ObservabilitySignal, RegionSink, run_multi_region_dr_eval,
)


def _sinks() -> list[RegionSink]:
    return [
        RegionSink(region="sg-primary", priority=1, max_replication_lag_ms=250, healthy=True),
        RegionSink(region="ap-standby", priority=2, max_replication_lag_ms=250, healthy=True),
    ]


def test_normal_dispatch_and_multi_channel_incident_fusion():
    router = MultiRegionDrRouter(_sinks(), min_corroborated_channels=2)
    written: list[tuple[str, str]] = []
    signals = [
        ObservabilitySignal("s1", ChannelKind.SERVER_SIDE, "payments", 0.9, 1000, {"err": 502}),
        ObservabilitySignal("s2", ChannelKind.CLIENT_SIDE, "payments", 0.85, 1050, {"crash": 1}),
        ObservabilitySignal("s3", ChannelKind.USER_FEEDBACK, "payments", 0.8, 1100, {"report": "fail"}),
    ]
    receipts = [router.dispatch_signal(s, lambda r, s: (written.append((r, s.signal_id)), f"{r}:{s.signal_id}")[1]) for s in signals]
    assert all(r.region == "sg-primary" and not r.duplicate for r in receipts)
    verdict = router.fuse_multi_channel_incident("payments", signals)
    assert verdict.incident_triggered is True and verdict.corroborated_channels == 3 and len(written) == 3


def test_empty_inputs_raise_clear_error():
    with pytest.raises(ObservabilityDrError, match="At least one region"):
        MultiRegionDrRouter([])
    router = MultiRegionDrRouter(_sinks())
    with pytest.raises(ObservabilityDrError, match="signal_id"):
        router.dispatch_signal(ObservabilitySignal("", ChannelKind.SERVER_SIDE, "api", 0.5, 1000, {}), lambda r, s: "ok")
    with pytest.raises(ObservabilityDrError, match="signals"):
        router.fuse_multi_channel_incident("api", [])


def test_malformed_channel_lag_and_severity_rejected():
    with pytest.raises(ObservabilityDrError, match="max_replication_lag_ms"):
        RegionSink(region="sg", priority=1, max_replication_lag_ms=-1)
    with pytest.raises(ObservabilityDrError, match="severity"):
        ObservabilitySignal("s-bad", ChannelKind.SERVER_SIDE, "api", 1.5, 1000, {})
    with pytest.raises(ObservabilityDrError, match="channel"):
        ObservabilitySignal("s-ch", "unknown_channel", "api", 0.5, 1000, {})  # type: ignore[arg-type]


def test_exact_lag_and_corroboration_boundaries():
    ok_sinks = [RegionSink("sg-primary", 1, 250, 250), RegionSink("ap-standby", 2, 250, 20)]
    router = MultiRegionDrRouter(ok_sinks, min_corroborated_channels=2)
    s_ok = ObservabilitySignal("b1", ChannelKind.SERVER_SIDE, "checkout", 0.9, 1000, {})
    assert router.dispatch_signal(s_ok, lambda r, s: r).region == "sg-primary"

    lag_sinks = [RegionSink("sg-primary", 1, 250, 251), RegionSink("ap-standby", 2, 250, 20)]
    s_fail = ObservabilitySignal("b2", ChannelKind.CLIENT_SIDE, "checkout", 0.9, 1001, {})
    assert MultiRegionDrRouter(lag_sinks, min_corroborated_channels=2).dispatch_signal(s_fail, lambda r, s: r).region == "ap-standby"
    assert router.fuse_multi_channel_incident("checkout", [s_ok]).incident_triggered is False
    assert router.fuse_multi_channel_incident("checkout", [s_ok, s_fail]).incident_triggered is True


def test_primary_timeout_fails_over_and_total_outage_raises_clearly():
    router = MultiRegionDrRouter(_sinks())
    def flaky(region: str, sig: ObservabilitySignal) -> str:
        if region == "sg-primary":
            raise TimeoutError("sg-primary write timed out after 250ms")
        return f"{region}:{sig.signal_id}"

    receipt = router.dispatch_signal(ObservabilitySignal("t1", ChannelKind.SERVER_SIDE, "feed", 0.95, 2000, {}), flaky)
    assert receipt.region == "ap-standby" and receipt.failed_over is True

    with pytest.raises(AllRegionsUnavailableError, match="All 2 observability regions failed"):
        router.dispatch_signal(
            ObservabilitySignal("t2", ChannelKind.SERVER_SIDE, "feed", 0.95, 2001, {}),
            lambda r, s: (_ for _ in ()).throw(ConnectionError(f"{r} down")),
        )


def test_idempotent_retry_conservation_property_and_fixed_eval():
    rng = random.Random(2026)
    router = MultiRegionDrRouter(_sinks())
    seen: dict[str, int] = {}
    last_sig: ObservabilitySignal | None = None
    for i in range(200):
        if last_sig is not None and rng.random() <= 0.25:
            sig = last_sig
        else:
            ch = [ChannelKind.SERVER_SIDE, ChannelKind.CLIENT_SIDE, ChannelKind.USER_FEEDBACK][i % 3]
            sig = ObservabilitySignal(f"sig-{i}", ch, "live-core", 0.7, 1000 + i, {"seq": i})
            last_sig = sig
        def partial(region: str, s: ObservabilitySignal) -> str:
            if region == "sg-primary" and int(s.signal_id.split("-")[1]) % 5 == 0:
                raise TimeoutError("simulated regional packet loss")
            seen[s.signal_id] = seen.get(s.signal_id, 0) + 1
            return region
        assert router.dispatch_signal(sig, partial).region in {"sg-primary", "ap-standby"}

    tampered = ObservabilitySignal(last_sig.signal_id, last_sig.channel, "live-core", 0.99, last_sig.timestamp_ms, {})
    with pytest.raises(ObservabilityDrError, match="mismatched payload"):
        router.dispatch_signal(tampered, lambda r, s: r)
    assert all(c == 1 for c in seen.values()) and router.dispatched_count == len(seen)
    ev = run_multi_region_dr_eval()
    assert ev["passed"] == ev["total"] == 12 and ev["baseline_passed"] < ev["passed"]
