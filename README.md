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

## Verify-and-Repair Quality Loop

Production quality assurance and automated envelope repair loop (`verify_output`, `repair_output`) for generative UI components and agent surface action payloads. Scores incoming payloads from 0 to 100 against a declarative rubric (`rubric.json`), mechanically repairs routine formatting, whitespace, default structures, and bounded numeric scores across up to 3 iterative rounds, logs an append-only JSONL audit ledger, and reports non-mechanical defects for human review without speculative guessing.

### Scoring Rubric

Passing score threshold: **80 / 100**. Maximum repair rounds: **3**.

| Check ID | Weight | Category | Fault Type | Verification & Repair Rule |
|:---|:---:|:---|:---|:---|
| `required_envelope` | 20 | Schema | Mechanical | Enforces required fields (`surface_id`, `component_type`, `props`, `status`). Defaults missing `props` to `{}` and `status` to `"READY"`. Missing IDs are reported as non-mechanical. |
| `title_formatting` | 20 | Content | Mechanical | Validates non-empty title/label. Strips non-printable control characters (`\x00-\x1f`) and normalizes multi-space runs to single space. |
| `component_type_valid` | 20 | Semantics | Non-Mechanical | Verifies component type belongs to supported UI catalog (`button`, `card`, `form`, `modal`, `table`, `input`, `chart`). Unrecognized types are reported for human review. |
| `confidence_score_bounds` | 20 | Metric | Mechanical | Validates confidence score in `[0.0, 1.0]`. Clamps out-of-range floats or defaults missing scores to `1.0`. Non-numeric values are reported. |
| `props_integrity` | 20 | Security | Mechanical | Strictly rejects prototype pollution keys (`__proto__`, `constructor`, `prototype`) from `props` dictionary. Removes malicious keys automatically. |

### Before / After Example

```python
from surface_karya import verify_output, repair_output

# 1. Incoming payload with routine mechanical faults
broken_payload = {
    "surface_id": "surface_checkout_card",
    "component_type": "card",
    "title": "  Payment   Details\x00\x07  ",  # Control characters & dirty whitespace
    "confidence_score": 1.45,                 # Out of range (>1.0)
    "props": {
        "elevation": 2,
        "__proto__": {"isAdmin": True},       # Prototype pollution key
    },
    # Missing status
}

# Initial score before repair
score_before = verify_output(broken_payload)
print(f"Before: score={score_before.score}/100, passed={score_before.passed}")
# Output: Before: score=40/100, passed=False

# 2. Automated repair loop with JSONL audit trail
repair_result = repair_output(broken_payload, ledger_path="./repair_ledger.jsonl", max_rounds=3)
print(f"After: score={repair_result.final_score}/100, passed={repair_result.passed}")
print(f"Repairs: {repair_result.repaired_fields}")
# Output: After: score=100/100, passed=True
# Output: Repairs: ['status', 'title', 'confidence_score', 'props_security']
```

### Limits
- Non-mechanical structural decisions (such as determining the semantic layout of an unrecognized widget or assigning new identifiers) are reported in `unresolved_issues` for human review rather than invented by heuristics.
- Repair iterations are hard-capped at 3 rounds to guarantee deterministic execution bounds.

## License
MIT
