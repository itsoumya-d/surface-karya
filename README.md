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

## Model Training and Inference Pipeline (Quantization, Distillation, Acceleration)

The `surface_karya.inference_pipeline` module provides pipelines for model quantization (FP16, INT8, INT4), soft-target knowledge distillation calibration (KL divergence), and throughput/latency acceleration benchmarking.

### Features
- Symmetric and asymmetric weight quantization with min/max scale and zero-point calibration.
- Reversible dequantization with bounded reconstruction error.
- Soft-target distillation loss calibration across temperature scales ($T^2$-scaled KL-divergence).
- Latency and throughput simulation across batch sizes and parameter precision tiers.

### Runnable Example

```python
from surface_karya.inference_pipeline import (
    ModelPipelineEngine,
    ModelPrecisionProfile,
    QuantizationType,
    DistillationConfig,
)

engine = ModelPipelineEngine(max_batch_size=64)

# 1. Quantize model weights to INT8
weights = [-0.85, -0.2, 0.0, 0.45, 1.1]
q_weights, scale, zero_point = engine.quantize_weights(weights, QuantizationType.INT8)

# 2. Evaluate distillation loss with temperature scaling
cfg = DistillationConfig(teacher_model="teacher-large", student_model="student-small", temperature=2.5)
loss = engine.calibrate_distillation_loss([1.2, 0.5, -0.3], [1.1, 0.4, -0.2], cfg)

# 3. Benchmark throughput and memory savings
profile = ModelPrecisionProfile("domain-lm-7b", parameter_count=7_000_000_000, precision=QuantizationType.INT4)
bench = engine.benchmark_inference(profile, prompt_tokens=128, max_generation_tokens=128, batch_size=4)
print(f"Throughput: {bench.throughput_tokens_per_sec} tok/s, Memory saved: {bench.memory_saved_percent}%")
```

### Limits
- Quantization is performed in pure Python without custom hardware assembly kernels.
- Memory estimation models parameter storage and excludes KV cache overhead.

## License
MIT
