"""Tests for production service availability monitor."""
import pytest
from surface_karya.availability_monitor import (
    IncidentSeverity, ProbeStatus, ProductionAvailabilityMonitor, ServiceEndpoint,
)


def test_service_availability_normal_health_probes():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("gw", "https://api.gw.net/health", 5.0, 99.9, 250.0))
    for i in range(100):
        monitor.record_probe("gw", ProbeStatus.HEALTHY, 20.0 + (i % 30), 1000.0 + i)
    m = monitor.evaluate_availability("gw")
    assert m.total_probes == 100 and m.successful_probes == 100 and m.availability_percentage == 100.0
    assert m.active_incident is None and 20.0 <= m.p50_latency_ms <= 50.0


def test_service_availability_empty_endpoint_registry():
    monitor = ProductionAvailabilityMonitor()
    with pytest.raises(KeyError, match="not registered"):
        monitor.evaluate_availability("missing-service")
    with pytest.raises(KeyError, match="not registered"):
        monitor.record_probe("empty-svc", ProbeStatus.HEALTHY, 10.0, 1.0)


def test_service_availability_invalid_malformed_probe_url():
    monitor = ProductionAvailabilityMonitor()
    with pytest.raises(ValueError, match="cannot be empty"):
        monitor.register_endpoint(ServiceEndpoint("", "https://valid.com"))
    with pytest.raises(ValueError, match="Invalid URL"):
        monitor.register_endpoint(ServiceEndpoint("bad", "ftp://net/health"))
    with pytest.raises(ValueError, match="positive"):
        monitor.register_endpoint(ServiceEndpoint("to", "https://h/p", timeout_seconds=-1.0))
    with pytest.raises(ValueError, match="between"):
        monitor.register_endpoint(ServiceEndpoint("sla", "https://h/p", target_sla_percent=105.0))


def test_service_availability_boundary_sla_thresholds():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("auth", "https://auth.net/ping", 5.0, 99.0))
    for i in range(99):
        monitor.record_probe("auth", ProbeStatus.HEALTHY, 15.0, float(i))
    monitor.record_probe("auth", ProbeStatus.UNAVAILABLE, 500.0, 100.0)
    m = monitor.evaluate_availability("auth")
    assert m.availability_percentage == 99.0 and m.active_incident is None
    monitor.record_probe("auth", ProbeStatus.UNAVAILABLE, 500.0, 101.0)
    assert monitor.evaluate_availability("auth").active_incident == IncidentSeverity.SEV2


def test_service_availability_dependency_timeout_failure():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("storage", "https://storage.net/h", 5.0, 99.9))
    for i in range(10):
        monitor.record_probe("storage", ProbeStatus.HEALTHY, 30.0, float(i))
    for i in range(15):
        monitor.record_probe("storage", ProbeStatus.UNAVAILABLE, 5000.0, float(10 + i), "Timeout")
    m = monitor.evaluate_availability("storage")
    assert m.total_probes == 25 and m.availability_percentage == 40.0
    assert m.active_incident == IncidentSeverity.SEV1


def test_service_availability_property_monotonic_incident_counts():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("e1", "https://e1.net/p"))
    monitor.register_endpoint(ServiceEndpoint("e2", "https://e2.net/p"))
    monitor.record_probe("e1", ProbeStatus.HEALTHY, 10.0, 1.0)
    monitor.record_probe("e1", ProbeStatus.DEGRADED, 150.0, 2.0)
    monitor.record_probe("e2", ProbeStatus.HEALTHY, 12.0, 3.0)
    summary = monitor.get_fleet_summary()
    assert len(summary) == 2
    for m in summary.values():
        assert m.total_probes >= m.successful_probes and 0.0 <= m.availability_percentage <= 100.0
