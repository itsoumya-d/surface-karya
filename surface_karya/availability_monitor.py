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
