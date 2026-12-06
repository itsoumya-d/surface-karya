"""Tests for the Prometheus text exporter and alert-rule evaluation."""
import math
import re

import pytest

from surface_karya.availability_monitor import (
    IncidentSeverity,
    PrometheusAlertRule,
    ProbeStatus,
    ProductionAvailabilityMonitor,
    ServiceEndpoint,
    evaluate_alerts,
    render_prometheus_text,
)

SAMPLE_RE = re.compile(r"^surface_karya_[a-z0-9_]+(\{.*\})? ([0-9.eE+-]+)$")


def _healthy_monitor(name="gw", count=100):
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint(name, "https://api.gw.net/health", 5.0, 99.9, 250.0))
    for i in range(count):
        monitor.record_probe(name, ProbeStatus.HEALTHY, 20.0 + (i % 30), 1000.0 + i)
    return monitor


def test_prometheus_text_export_normal_case():
    text = render_prometheus_text(_healthy_monitor())

    assert "# TYPE surface_karya_availability_percentage gauge" in text
    assert 'surface_karya_availability_percentage{endpoint="gw"} 100.0' in text
    assert 'surface_karya_probes_total{endpoint="gw"} 100' in text
    assert 'surface_karya_sla_target_percentage{endpoint="gw"} 99.9' in text

    alerts = evaluate_alerts(_healthy_monitor(), [
        PrometheusAlertRule("avail-low", "gw", "availability_percentage", "<", 99.9),
        PrometheusAlertRule("p99-high", "gw", "p99_latency_ms", ">", 250.0),
    ])
    assert [a.firing for a in alerts] == [False, False]


def test_prometheus_exporter_empty_input():
    monitor = ProductionAvailabilityMonitor()
    text = render_prometheus_text(monitor)
    assert "# HELP surface_karya_availability_percentage" in text
    assert "{endpoint=" not in text
    assert evaluate_alerts(monitor, []) == []


def test_prometheus_alert_rules_malformed_input():
    monitor = _healthy_monitor()
    with pytest.raises(ValueError, match="metric"):
        evaluate_alerts(monitor, [PrometheusAlertRule("r", "gw", "bogus_metric", "<", 1.0)])
    with pytest.raises(ValueError, match="operator"):
        evaluate_alerts(monitor, [PrometheusAlertRule("r", "gw", "availability_percentage", "==", 1.0)])
    with pytest.raises(ValueError, match="threshold"):
        evaluate_alerts(monitor, [PrometheusAlertRule("r", "gw", "availability_percentage", "<", math.inf)])
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_alerts(monitor, [
            PrometheusAlertRule("dup", "gw", "availability_percentage", "<", 99.9),
            PrometheusAlertRule("dup", "gw", "p99_latency_ms", ">", 250.0),
        ])


def test_prometheus_alert_boundary_exactly_at_threshold():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("auth", "https://auth.net/ping", 5.0, 99.0))
    for i in range(99):
        monitor.record_probe("auth", ProbeStatus.HEALTHY, 15.0, float(i))
    monitor.record_probe("auth", ProbeStatus.UNAVAILABLE, 500.0, 100.0)

    at_threshold = evaluate_alerts(monitor, [
        PrometheusAlertRule("avail", "auth", "availability_percentage", "<", 99.0),
    ])
    assert at_threshold[0].current_value == 99.0
    assert at_threshold[0].firing is False

    below = evaluate_alerts(monitor, [
        PrometheusAlertRule("avail", "auth", "availability_percentage", "<", 99.01),
    ])
    assert below[0].firing is True


def test_prometheus_alert_dependency_failure_missing_endpoint():
    monitor = _healthy_monitor()
    with pytest.raises(KeyError, match="not registered"):
        evaluate_alerts(monitor, [
            PrometheusAlertRule("r", "missing-svc", "availability_percentage", "<", 99.0),
        ])


def test_prometheus_alert_fires_with_severity_on_outage():
    monitor = ProductionAvailabilityMonitor()
    monitor.register_endpoint(ServiceEndpoint("storage", "https://storage.net/h", 5.0, 99.9))
    for i in range(10):
        monitor.record_probe("storage", ProbeStatus.HEALTHY, 30.0, float(i))
    for i in range(15):
        monitor.record_probe("storage", ProbeStatus.UNAVAILABLE, 5000.0, float(10 + i), "Timeout")

    alerts = evaluate_alerts(monitor, [
        PrometheusAlertRule("storage-down", "storage", "availability_percentage", "<", 95.0, IncidentSeverity.SEV1),
    ])
    assert alerts[0].firing is True
    assert alerts[0].severity == IncidentSeverity.SEV1
    assert alerts[0].current_value == 40.0


def test_prometheus_render_property_deterministic_parseable_and_escaped():
    monitor = _healthy_monitor('we"ird\\name\nline')
    first = render_prometheus_text(monitor)
    second = render_prometheus_text(monitor)
    assert first == second

    sample_lines = [line for line in first.splitlines() if line.startswith("surface_karya_")]
    assert len(sample_lines) == 4
    for line in sample_lines:
        assert SAMPLE_RE.match(line), line
        float(line.rsplit(" ", 1)[1])
    assert 'we\\"ird\\\\name\\nline' in first
