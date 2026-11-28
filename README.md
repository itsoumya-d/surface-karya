# surface-karya

Cross-platform Generative UI and agent-action runtime with human-in-the-loop verification.

## Production Services Availability Monitor

The `surface_karya.availability_monitor` module tracks service availability, probe health, latency percentiles (p50/p95/p99), and SLA incident alerts.

### Features
- Service endpoint registration with SLA and latency SLO thresholds.
- Fine-grained probe recording (healthy, degraded, unavailable).
- Percentile calculation (p50, p95, p99) over probe windows.
- Automatic incident classification (SEV1, SEV2, SEV3).

### Runnable Example

```python
from surface_karya.availability_monitor import (
    ProductionAvailabilityMonitor, ServiceEndpoint, ProbeStatus
)

monitor = ProductionAvailabilityMonitor()
monitor.register_endpoint(ServiceEndpoint("api", "https://api.internal/health", target_sla_percent=99.95))
monitor.record_probe("api", ProbeStatus.HEALTHY, latency_ms=45.2, timestamp=1700000000.0)

metrics = monitor.evaluate_availability("api")
print(f"Availability: {metrics.availability_percentage}%, Incident: {metrics.active_incident}")
```

### Limits
- Metrics are evaluated in-memory over sliding windows.
- External emission requires Prometheus / CloudWatch exporters.

## License
MIT
