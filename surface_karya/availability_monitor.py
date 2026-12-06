"""Production services availability monitor and SLA evaluator."""
from dataclasses import dataclass
from enum import Enum
import math
from typing import Dict, List, Optional
import urllib.parse


class ProbeStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"


class IncidentSeverity(str, Enum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"


@dataclass
class ServiceEndpoint:
    name: str
    url: str
    timeout_seconds: float = 5.0
    target_sla_percent: float = 99.99
    max_p99_latency_ms: float = 500.0


@dataclass
class ProbeResult:
    endpoint_name: str
    status: ProbeStatus
    latency_ms: float
    timestamp: float
    error_message: Optional[str] = None


@dataclass
class AvailabilityMetrics:
    total_probes: int
    successful_probes: int
    availability_percentage: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    active_incident: Optional[IncidentSeverity] = None


class ProductionAvailabilityMonitor:
    def __init__(self) -> None:
        self._endpoints: Dict[str, ServiceEndpoint] = {}
        self._probes: Dict[str, List[ProbeResult]] = {}

    def register_endpoint(self, endpoint: ServiceEndpoint) -> None:
        if not endpoint.name or not endpoint.name.strip():
            raise ValueError("Endpoint name cannot be empty")
        parsed = urllib.parse.urlparse(endpoint.url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid URL for endpoint: {endpoint.url}")
        if endpoint.timeout_seconds <= 0:
            raise ValueError("Timeout seconds must be positive")
        if not (0.0 <= endpoint.target_sla_percent <= 100.0):
            raise ValueError("Target SLA percent must be between 0.0 and 100.0")
        self._endpoints[endpoint.name] = endpoint
        self._probes.setdefault(endpoint.name, [])

    def get_endpoint(self, endpoint_name: str) -> ServiceEndpoint:
        if endpoint_name not in self._endpoints:
            raise KeyError(f"Endpoint '{endpoint_name}' not registered")
        return self._endpoints[endpoint_name]

    def record_probe(
        self, endpoint_name: str, status: ProbeStatus, latency_ms: float, timestamp: float, error_message: Optional[str] = None
    ) -> ProbeResult:
        if endpoint_name not in self._endpoints:
            raise KeyError(f"Endpoint '{endpoint_name}' not registered")
        if latency_ms < 0:
            raise ValueError("Latency cannot be negative")
        res = ProbeResult(endpoint_name, status, latency_ms, timestamp, error_message)
        self._probes[endpoint_name].append(res)
        return res

    def _percentile(self, vals: List[float], p: float) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        k = (len(s) - 1) * (p / 100.0)
        f, c = math.floor(k), math.ceil(k)
        return s[int(k)] if f == c else s[f] * (c - k) + s[c] * (k - f)

    def evaluate_availability(self, endpoint_name: str) -> AvailabilityMetrics:
        if endpoint_name not in self._endpoints:
            raise KeyError(f"Endpoint '{endpoint_name}' not registered")
        probes = self._probes[endpoint_name]
        if not probes:
            return AvailabilityMetrics(0, 0, 100.0, 0.0, 0.0, 0.0, None)
        endpoint = self._endpoints[endpoint_name]
        successful = sum(1 for p in probes if p.status == ProbeStatus.HEALTHY)
        avail = (successful / len(probes)) * 100.0
        lats = [p.latency_ms for p in probes]
        p99 = self._percentile(lats, 99.0)
        incident = None
        if avail < 95.0:
            incident = IncidentSeverity.SEV1
        elif avail < endpoint.target_sla_percent:
            incident = IncidentSeverity.SEV2
        elif p99 > endpoint.max_p99_latency_ms:
            incident = IncidentSeverity.SEV3
        return AvailabilityMetrics(
            len(probes), successful, round(avail, 4),
            round(self._percentile(lats, 50.0), 2), round(self._percentile(lats, 95.0), 2),
            round(p99, 2), incident,
        )

    def get_fleet_summary(self) -> Dict[str, AvailabilityMetrics]:
        return {name: self.evaluate_availability(name) for name in self._endpoints}


@dataclass
class PrometheusAlertRule:
    name: str
    endpoint_name: str
    metric: str
    operator: str
    threshold: float
    severity: IncidentSeverity = IncidentSeverity.SEV2


@dataclass
class AlertInstance:
    rule_name: str
    endpoint_name: str
    metric: str
    operator: str
    threshold: float
    current_value: float
    severity: IncidentSeverity
    firing: bool


_ALERT_METRICS = ("availability_percentage", "p99_latency_ms")


def _validate_alert_rule(rule: PrometheusAlertRule) -> None:
    if not rule.name or not rule.name.strip():
        raise ValueError("Alert rule name cannot be empty")
    if not rule.endpoint_name or not rule.endpoint_name.strip():
        raise ValueError("Alert rule endpoint cannot be empty")
    if rule.metric not in _ALERT_METRICS:
        raise ValueError(
            f"Invalid alert metric: {rule.metric}. Next: use one of {', '.join(_ALERT_METRICS)}"
        )
    if rule.operator not in ("<", ">"):
        raise ValueError(f"Invalid alert operator: {rule.operator}. Next: use '<' or '>'")
    if not math.isfinite(rule.threshold) or rule.threshold < 0:
        raise ValueError(f"Invalid alert threshold: {rule.threshold}. Next: use a finite threshold >= 0")


def evaluate_alerts(
    monitor: ProductionAvailabilityMonitor,
    rules: List[PrometheusAlertRule],
) -> List[AlertInstance]:
    """Evaluate alert rules against each endpoint's current AvailabilityMetrics."""
    seen = set()
    instances: List[AlertInstance] = []
    for rule in rules:
        _validate_alert_rule(rule)
        if rule.name in seen:
            raise ValueError(f"duplicate alert rule name: {rule.name}")
        seen.add(rule.name)
        metrics = monitor.evaluate_availability(rule.endpoint_name)
        current = float(getattr(metrics, rule.metric))
        firing = current < rule.threshold if rule.operator == "<" else current > rule.threshold
        instances.append(AlertInstance(
            rule_name=rule.name,
            endpoint_name=rule.endpoint_name,
            metric=rule.metric,
            operator=rule.operator,
            threshold=float(rule.threshold),
            current_value=current,
            severity=rule.severity,
            firing=firing,
        ))
    return instances


def _escape_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_prometheus_text(monitor: ProductionAvailabilityMonitor) -> str:
    """Render the fleet as Prometheus text exposition format (one sample per
    endpoint per metric, sorted by endpoint name for deterministic output)."""
    summary = monitor.get_fleet_summary()
    names = sorted(summary)

    def block(metric_name: str, help_text: str, metric_type: str, samples: List[str]) -> List[str]:
        lines = [f"# HELP {metric_name} {help_text}", f"# TYPE {metric_name} {metric_type}"]
        lines.extend(samples)
        return lines

    def sample(metric_name: str, endpoint: str, value) -> str:
        return f'{metric_name}{{endpoint="{_escape_label_value(endpoint)}"}} {value}'

    lines: List[str] = []
    lines.extend(block(
        "surface_karya_availability_percentage",
        "Probe availability percentage per endpoint.",
        "gauge",
        [sample("surface_karya_availability_percentage", n, summary[n].availability_percentage) for n in names],
    ))
    lines.extend(block(
        "surface_karya_p99_latency_milliseconds",
        "Probe p99 latency in milliseconds per endpoint.",
        "gauge",
        [sample("surface_karya_p99_latency_milliseconds", n, summary[n].p99_latency_ms) for n in names],
    ))
    lines.extend(block(
        "surface_karya_probes_total",
        "Total probes recorded per endpoint.",
        "counter",
        [sample("surface_karya_probes_total", n, summary[n].total_probes) for n in names],
    ))
    lines.extend(block(
        "surface_karya_sla_target_percentage",
        "Target SLA percentage per endpoint.",
        "gauge",
        [sample("surface_karya_sla_target_percentage", n, monitor.get_endpoint(n).target_sla_percent) for n in names],
    ))
    return "\n".join(lines) + "\n"
