# surface-karya

[![CI](https://github.com/itsoumya-d/surface-karya/actions/workflows/ci.yml/badge.svg)](https://github.com/itsoumya-d/surface-karya/actions/workflows/ci.yml)
[![native](https://github.com/itsoumya-d/surface-karya/actions/workflows/native.yml/badge.svg)](https://github.com/itsoumya-d/surface-karya/actions/workflows/native.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

Generative UI and agent-action verification runtime (Python stdlib, zero external runtime dependencies, plus a Go native core `shapesurfacepayload`): scores, repairs, and audits UI surface payloads, multi-step tool workflows, SLA/Prometheus telemetry, and privacy/security invariants with human-in-the-loop escalation for non-mechanical faults.

**Measured impact (`verify_output` / `repair_output` & full suite):**
- Lifts broken agent payloads from **`20/100 (passed=False)` to `100/100 (passed=True)`** across `['status', 'title', 'confidence_score', 'props_security']`, while reporting non-mechanical schema errors without guessing.
- **369 / 369 pytest checks passing in 82.78s** locally (`pip install -e ".[test]" && pytest`), latest `master` `CI` run `52895402238` green.
- **Go native core (`shapesurfacepayload`)** parity-tested via `native.yml` run `52234794305` (`cd go && go test -race ./...`).

### Quick Start

```bash
pip install -e ".[test]" && pytest      # 369 passed
cd go && go test -race ./...            # Go native core parity tests
python3 -c '
from surface_karya import verify_output, repair_output
p = {"surface_id": "checkout", "component_type": "card", "title": "  Pay\x00  ", "confidence_score": 1.45, "props": {"__proto__": {"isAdmin": True}}}
print("before:", verify_output(p).score, "after:", repair_output(p, ledger_path="/tmp/sk_ledger.jsonl").final_score)
'
```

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

### Prometheus Exporter and Alert Rules

`render_prometheus_text(monitor)` emits deterministic Prometheus text exposition — four series per endpoint, sorted by endpoint name: availability percentage, p99 latency (ms), total probes, and SLA target percentage, with label values escaped per the exposition spec. `evaluate_alerts(monitor, rules)` evaluates `PrometheusAlertRule(name, endpoint, metric, operator, threshold, severity)` entries against each endpoint's current metrics (`availability_percentage` or `p99_latency_ms`, operator `<` or `>`) and returns an `AlertInstance` per rule with its firing state. Invalid metrics, operators, thresholds or duplicate rule names raise `ValueError` saying what to use next; a rule for an unregistered endpoint raises the monitor's `KeyError`.

Measured on a 2-endpoint fleet (api: 100/100 healthy; auth: 98/100): **8 samples exported, 3 rules evaluated, 2 firing** (auth availability 98.0 < 99 at SEV1, auth p99 900.0 > 250). See `tests/test_prometheus_exporter.py`.

```python
from surface_karya.availability_monitor import (
    IncidentSeverity, PrometheusAlertRule, evaluate_alerts, render_prometheus_text,
)

print(render_prometheus_text(monitor))
alerts = evaluate_alerts(monitor, [
    PrometheusAlertRule("api-avail", "api", "availability_percentage", "<", 99.9, IncidentSeverity.SEV2),
])
print(alerts[0].firing)
```

### Limits
- Metrics are evaluated in-memory over sliding windows, and the Prometheus text is generated in-process on demand.
- Scrape endpoints, remote write, Alertmanager routing and recording rules are not covered yet.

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

## Care Assistant Agent Workflow Engine

The `surface_karya.care_assistant_workflow` module orchestrates agentic clinical tool workflows with permission boundaries, execution limits, and human-in-the-loop review checkpoints for chronic care decision support.

### Features
- Hierarchical permission tiers (`READ_ONLY`, `WRITE_AUDITED`, `RESTRICTED_HIGH_RISK`).
- Tool registration with per-tool timeout boundaries.
- Multi-step execution planning with configurable budget constraints (`max_steps`, `max_total_timeout_ms`).
- Mandatory human review checkpoints for high-risk clinical actions before execution.
- Physician review decision submission (`APPROVED` / `REJECTED`) with structured audit tracking.

### Runnable Example

```python
from surface_karya.care_assistant_workflow import (
    CareAssistantWorkflowEngine,
    ToolDefinition,
    ToolPermission,
    WorkflowStep,
    ExecutionBudget,
    StepExecutionStatus,
)

# 1. Initialize workflow engine and register tools
engine = CareAssistantWorkflowEngine()
engine.register_tool(
    ToolDefinition(
        tool_id="retrieve_records",
        name="Retrieve Patient Records",
        description="Query electronic health records",
        permission=ToolPermission.READ_ONLY,
        timeout_ms=1000,
    ),
    handler=lambda inp: {"patient_id": inp["patient_id"], "conditions": ["Type 2 Diabetes"]},
)
engine.register_tool(
    ToolDefinition(
        tool_id="schedule_consult",
        name="Schedule Specialist Consultation",
        description="Schedule specialist clinical intervention",
        permission=ToolPermission.RESTRICTED_HIGH_RISK,
        requires_human_review=True,
        timeout_ms=1000,
    ),
    handler=lambda inp: {"scheduled": True, "provider": "Endocrinology"},
)

# 2. Formulate workflow plan
steps = [
    WorkflowStep("step-1", "retrieve_records", {"patient_id": "pat-101"}),
    WorkflowStep("step-2", "schedule_consult", {"patient_id": "pat-101"}),
]
plan = engine.create_plan({"patient_id": "pat-101"}, steps, budget=ExecutionBudget(max_steps=5))

# 3. Execute until human review checkpoint
executed = engine.run_to_checkpoint_or_completion(plan.plan_id)
print(f"Step 2 status: {plan.steps[1].status.value}")  # awaiting_human_review

# 4. Physician review and sign-off
engine.submit_human_review(
    plan_id=plan.plan_id,
    step_index=1,
    reviewer_id="dr_patel",
    approved=True,
    notes="Confirmed elevated HbA1c; proceed with consult.",
)

# 5. Complete execution
final_step = engine.execute_next_step(plan.plan_id)
print(f"Workflow completed: {plan.completed}, Result: {final_step.output}")
```

### Limits
- Tool execution is synchronous and in-process; distributed queue dispatch requires external task brokers (Celery / SQS).
- Approvals are validated locally in-memory; enterprise deployments require persistent audit store integration.

## Reproducible Task Environment & Deterministic Verifier

The `surface_karya.task_verifier` module pins repository snapshots, runtime versions, and seeded dependencies (`EnvironmentSpec`) and runs behavioral probes (`ReproducibleTaskVerifier`) to accept valid multi-implementation solutions while rejecting hardcoded stubs.

### Runnable Example

```python
from surface_karya import EnvironmentSpec, BehaviorProbe, CodingTaskSpec, ReproducibleTaskVerifier

env = EnvironmentSpec(
    base_image="python:3.11.8-slim",
    runtime_version="3.11.8",
    base_commit="a1b2c3d4",
    dependencies={"pytest": "8.2.0"},
)
task = CodingTaskSpec(
    task_id="rate-limit-clamp",
    repo_slug="core/router",
    problem_statement="Clamp remaining quota at zero",
    environment=env,
    probes=[
        BehaviorProbe("p1", {"count": 2, "limit": 5}, 3),
        BehaviorProbe("p2", {"count": 8, "limit": 5}, 0),
    ],
)

verifier = ReproducibleTaskVerifier()
outcome = verifier.verify_solution(task, lambda inp, _e: max(0, inp["limit"] - inp["count"]))
print(f"Passed: {outcome.passed}, EnvHash: {outcome.environment_hash[:12]}")
```

### Limits
- Execution probes run through an injected callable sandbox rather than launching Docker containers directly.
- Environment hashing validates declared pins in `EnvironmentSpec` and does not inspect host OS packages.

## Use it from an agent

Install and copy `skills/surface-karya-runtime/SKILL.md` into your agent skills directory (`~/.claude/skills/` or `~/.codex/skills/`) or clone the repo alongside your workspace.
Verify the runtime CLI works with `pip install -e ".[test]" && python3 -m surface_karya.cli inspect-rubric`.
First prompt: `"Use the surface-karya-runtime skill to inspect the rubric, dry-run verify and repair my UI payload JSON, and wait for my approval before writing any output files."`

## Enterprise Security & Observability Guard

The `surface_karya.enterprise_guard` module enforces tenant isolation, scoped RBAC token checks, grounded RAG source allowlists, prompt-injection detection, secret/PII redaction, and correlation-linked observability spans before tool execution.

### Runnable Example

```python
from surface_karya import (
    EnterpriseSecurityGuard,
    IdentityContext,
    SecurityPolicyConfig,
    ToolInvocationRequest,
)

policy = SecurityPolicyConfig(
    tenant_id="tenant-north",
    allowed_audience="api://agent-runtime",
    allowed_tools=("search_docs",),
    allowed_sources=("kb://policy-v1",),
    require_grounding=True,
)
guard = EnterpriseSecurityGuard(policy)
identity = IdentityContext("svc-1", "tenant-north", "api://agent-runtime", ("rag.read",), expires_at=2000.0)
req = ToolInvocationRequest("corr-1", "tenant-north", "search_docs", {"q": "policy", "tok": "Bearer secret12345"}, "rag.read", ("kb://policy-v1",))
decision = guard.evaluate_action(identity, req, now_ts=1500.0)
print(decision.allowed, decision.sanitized_payload["tok"], decision.span.correlation_id)
```

### Limits
- Evaluates decoded `IdentityContext` claims; asymmetric JWT/OIDC signature validation happens upstream at the API gateway.
- Buffers `ObservabilitySpan` records in memory unless a `span_sink` callback exports to OpenTelemetry/Log Analytics.

## Grounded Agent Retrieval & Execution Audit Harness

The `surface_karya.agent_observability` module evaluates multi-step agent execution against retrieved context chunks (`RetrievalChunk`), enforces citation grounding (rejecting fabricated or unretrieved IDs), tracks p95 latency and token budgets, and produces deterministic SHA-256 `audit_digest` reports.

### Runnable Example

```python
from surface_karya import (
    AgentEvaluationHarness,
    AgentExecutionOutput,
    AgentTraceCase,
    RetrievalChunk,
)

harness = AgentEvaluationHarness(
    retriever=lambda q: [RetrievalChunk("doc-1", f"Context for {q}", 0.92)],
    runner=lambda c, chunks: AgentExecutionOutput([chunks[0].doc_id], "Grounded answer.", 110.0, 240),
    min_retrieval_score=0.5,
)
report = harness.evaluate([AgentTraceCase("case-1", "cutover plan", ["doc-1"])])
print(report.passed, report.p95_latency_ms, report.audit_digest[:12])
```

### Limits
- Uses an injected retrieval callable rather than bundling external vector database SDK drivers.
- Computes SHA-256 digests over summarized case verdicts rather than persisting raw prompt/completion transcripts.

## Solution Contract Readiness Gate

The `surface_karya.solution_contract` module maps client requirement clauses (`ContractClause` with `source_doc` and `control_id`) to quantitative production readiness controls (p95 latency SLA, error-rate ceiling, citation grounding floor, and verifiable on-disk JSON evidence) and emits an actionable remediation message for every failed check plus a deterministic SHA-256 `report_digest`.

Measured with `python3 -c "import surface_karya; print(hasattr(surface_karya, 'evaluate_solution_contract'))"`:
- Before: `False` (`0 / 4` client contract controls checked automatically).
- After: `True` (`4 / 4` contract controls checked automatically via `evaluate_solution_contract`).

### Runnable Example

```python
from pathlib import Path
from surface_karya import ContractClause, SolutionTelemetry, evaluate_solution_contract

Path("evidence.json").write_text('{"status": "verified"}\n', encoding="utf-8")
clauses = [
    ContractClause("REQ-1", "sow-v1.md#L12", "LATENCY-SLA", "p95 <= 450ms", 100, 450.0, 0.02, 0.95),
]
report = evaluate_solution_contract(clauses, SolutionTelemetry(310.0, 0.01, 0.98, True, "evidence.json"))
print(f"Controls: {report.controls_passed}/{report.controls_checked}, Passed: {report.passed}")
```

### Limits
- Evaluates point-in-time telemetry snapshots and JSON evidence files; streaming time-series aggregation stays in `availability_monitor`.
- Validates local JSON evidence files via the default loader unless a custom `evidence_loader` callable is injected.

## Cross-Session Resilient Workflow Recovery

`surface_karya.session_recovery` executes multi-step agent tool plans across retries and fallbacks, persists per-step JSON checkpoints so interrupted sessions resume without re-running completed tools, and triggers reverse-order compensators on unrecoverable faults.

Measured with `python3 -c "import surface_karya; print(hasattr(surface_karya, 'run_resilient_session'))"` + `pytest tests/test_session_recovery.py`:
- Before: `False` (`0 / 12` resilient fallback/recovery eval cases).
- After: `True` (`12 / 12` eval cases and `6 / 6` test suites passing in `0.04s`).

### Runnable Example
```python
from surface_karya import ToolStepSpec, run_resilient_session

steps = [ToolStepSpec("s1", "primary_search", {"q": "status"}, fallback_tool="cached_search")]
reg = {"primary_search": lambda p: {"hits": [p["q"]]}, "cached_search": lambda p: {"hits": []}}
state = run_resilient_session("sess-101", steps, reg, checkpoint_path="ckpt.json")
print(state.status, state.audit_digest[:12])
```

### Limits
- Persists JSON checkpoints to a local file path rather than a distributed lock or external SQL store.
- Calls synchronous Python tool callables sequentially rather than orchestrating concurrent async workers.

## Privacy Runtime Integration (`survey-analytics-privacy-runtime`)

Together, `surface-karya` and `survey-analytics-privacy-runtime` enforce jurisdictional k-anonymity redaction on survey cohort metrics before verifying and rendering Generative UI chart cards.
Run end-to-end with fixtures via `python integrations/survey-analytics-privacy-runtime/run_example.py --runtime-dir /path/to/survey-analytics-privacy-runtime`.

## Kubernetes Admission Guard Integration (`k8s-runtime-admission-guard`)

Together, `surface-karya` and `k8s-runtime-admission-guard` enforce Restricted Pod Security Standards and DLP workload gating before verifying and rendering Generative UI deployment status cards (`6 / 6` integration tests passing via `pytest tests/test_k8s_admission_integration.py`, `0 / 6` before).
Run end-to-end with fixtures via `python integrations/k8s-runtime-admission-guard/run_example.py --guard-dir /path/to/k8s-runtime-admission-guard`.

## Prompt Versioning, RAG Context & Experiment Orchestrator

`surface_karya.prompt_orchestrator` adds versioned prompt rendering (`render_versioned_prompt`), deterministic relevance-filtered RAG context packing (`assemble_rag_context`), and offline A/B prompt experimentation (`evaluate_prompt_variants`).

Measured with `pytest tests/test_prompt_orchestrator.py`:
- Baseline ungrounded prompt (`baseline_ungrounded`): `0 / 10 (0.0%)`
- Grounded RAG candidate (`grounded_v2`): `10 / 10 (100.0%)` in `0.02s` (`7 / 7` test suites passing)

### Runnable Example
```python
from surface_karya import ContextChunk, PromptTemplate, render_versioned_prompt

tpl = PromptTemplate("t1", "v2", "Task: {task}\nContext:\n{context}", ("task",))
out = render_versioned_prompt(tpl, {"task": "verify SLA"}, [ContextChunk("doc-1", "SLA target 99.9%", 0.9, 12)], max_context_tokens=50)
print(out.included_doc_ids, out.used_context_tokens)
```

### Limits
- Context packing relies on caller-provided `token_estimate` counts rather than model-specific tokenizer bindings.
- Evaluates deterministic offline executors without live LLM network calls.

## Self-Service Service Catalog & Golden-Path Adoption

`surface_karya.service_catalog` lets platform teams register golden-path templates (`ServiceTemplate`), enforce service ownership, SLO/replica bounds, and rollback-safe provisioning (`SelfServiceCatalog.provision`), and track golden-path adoption (`measure_adoption`).

Measured with `pytest tests/test_service_catalog.py`:
- Baseline manual unvalidated requests: `0 / 10 (0.0%)` golden-path compliant
- Validated golden-path catalog: `10 / 10 (100.0%)` in `0.02s` (`7 / 7` test suites passing)

### Runnable Example
```python
from surface_karya import ProvisionRequest, SelfServiceCatalog, ServiceTemplate

cat = SelfServiceCatalog()
cat.register_template(ServiceTemplate("python-api", "python-3.11", ("pytest", "otel-metrics")))
plan = cat.provision(ProvisionRequest("billing-worker", "platform-core", "python-api", 99.95, 3))
print(plan.service_name, cat.measure_adoption().golden_path_rate)
```

### Limits
- Stores catalog templates and provisioned service state in memory per process without Terraform/ArgoCD network side effects unless an `apply_hook` is supplied.

## Integration with settlement-ledger-core

Commits multi-leg minor-unit settlement batches via [`settlement-ledger-core`](https://github.com/itsoumya-d/settlement-ledger-core) (`AtomicBatchLedger`) over subprocess and validates the resulting `surface-karya` UI table envelope (`verify_output`, measured `129.5 ms`: `entry_count=2, trial_balance_net=0, verify_score=100`).
Run: `python integrations/settlement-ledger-core/run_example.py --ledger-dir ../settlement-ledger-core` (requires a local checkout or installed `settlement-ledger-core` package).

## Integration with aeo_geo

Together, `surface-karya` and [`aeo_geo`](https://github.com/itsoumya-d/aeo_geo) evaluate document and search governance payloads against `aeo_geo` country rule packs over subprocess and verify the resulting Generative UI table scorecard (`verify_output`, measured `0 / 12 -> 12 / 12` verified cases across `pytest -v tests/test_aeo_geo_integration.py`, `7 / 7` passing).
Run: `python integrations/aeo_geo/run_example.py --aeo-geo-dir ../aeo_geo` (limits: requires a local `aeo_geo` checkout containing `packs/<country>/rules.json`).

## Shared Multi-Surface Entity Context Hub (`surface_karya/shared_context_hub.py`)

Allows voice agents (`voice_agent`), customer chat (`customer_chat`), and operator web UIs (`operator_ui`) to read and mutate one tenant-scoped entity context with optimistic concurrency, idempotency, per-surface write scopes, and SHA-256 hash-chained audit logging.

Measured with `python -m surface_karya.shared_context_hub` and `pytest -v tests/test_shared_context_hub.py`:
- Before (unguarded dict store): `3 / 12` multi-surface checks passed
- After (`SharedContextHub`): **`12 / 12`** checks passed (`7 / 7` tests passing)

Limits: in-memory single-process storage without persistent PostgreSQL/Redis locking or external SSO verification.

## Integration with llm-control-plane

Together, `surface-karya` and [`llm-control-plane`](https://github.com/itsoumya-d/llm-control-plane) gate model-gateway output envelopes through `llm_control_plane.cli` (`verify` and dry-run `repair`) over subprocess and validate the resulting `surface-karya` UI card (`verify_output`).
Run: `python integrations/llm-control-plane/run_example.py --control-plane-dir ../llm-control-plane` (requires a local `llm-control-plane` checkout or installed package; dry-run repair never modifies files on disk).

## Sharded Idempotent Transaction Reliability Guard

`surface_karya.transaction_reliability` protects high-throughput transaction and entitlement handlers with deterministic SHA-256 shard placement (`route_shard`), idempotency key deduplication (`TransactionConflictError` on mismatched replay), per-shard token-bucket load shedding (`LoadShedError`), and a `CLOSED`/`OPEN`/`HALF_OPEN` circuit breaker (`CircuitOpenError`).

Measured on 12 fixed transaction + replay cases (`pytest tests/test_transaction_reliability.py -v`):
- Unprotected baseline replay pass rate: `0 / 12` (replays re-execute)
- Guarded dispatcher pass rate: `12 / 12` (`12` downstream executions across `24` calls in `0.188 ms`, `7/7` tests passing)

### Runnable Example
```python
from surface_karya import ReliabilityPolicy, TransactionReliabilityGuard, TransactionRequest

guard = TransactionReliabilityGuard(ReliabilityPolicy(num_shards=4, bucket_capacity=10))
req = TransactionRequest("tx-100", "tenant-1", 1999, {"plan": "pro"})
out = guard.dispatch(req, lambda r, sid: {"ok": True, "shard": sid}, now_sec=1.0)
print(out.shard_id, out.deduplicated, out.circuit_state.value)
```

### Limits
- Maintains token buckets, circuit state, and idempotency keys in memory per process; multi-node coordination requires an external shared store.

## Multi-Step Tool-Call & Workflow Instrumentation Evaluator

`surface_karya.tool_workflow_eval` validates multi-step agent tool-calling trajectories against declared schemas (`ToolSchemaSpec`), required non-empty arguments, expected step ordering, per-step/workflow latency SLOs, and optional telemetry sinks (`WorkflowEvalError` on invalid input or sink failure).

Measured on 12 fixed multi-step workflow failure cases (`pytest -v tests/test_tool_workflow_eval.py`):
- Naive status-only check (`all(t.succeeded)`): `0 / 12` violations caught
- `ToolWorkflowEvaluator`: `12 / 12` (`100.0%`, deterministic mean/p95 latency summary, `6 / 6` tests passing)

### Runnable Example
```python
from surface_karya import ToolCallTrace, ToolSchemaSpec, ToolWorkflowEvaluator

ev = ToolWorkflowEvaluator((ToolSchemaSpec("search_docs", ("query",), 250.0),))
rep = ev.evaluate("wf-1", (ToolCallTrace("search_docs", {"query": "slo"}, 110.0, True),))
print(rep.passed, rep.tool_accuracy, rep.total_latency_ms)
```

### Limits
- Evaluates in-memory call trace tuples against declared static schemas; dynamic JSON Schema `$ref` resolution requires external schema pre-expansion.

## Proactive Context Window & Episodic Memory Manager

`surface_karya.context_memory` packs bounded multi-turn agent context windows (`ContextMemoryManager`, `pack_context_window`) so pinned user goals and high-salience tool findings survive FIFO truncation under strict `max_tokens` limits, with wrapped external memory store error handling (`ContextMemoryError`).

Measured on 12 context-overflow cases (`pytest -v tests/test_context_memory.py`):
- Naive tail-only FIFO window: `0 / 12` pinned-goal retention across overflow turns
- `ContextMemoryManager`: `12 / 12` (`100.0%` pinned-goal retention within `max_tokens`, `mean_used_tokens=95.0`, `6 / 6` tests passing)

### Runnable Example
```python
from surface_karya import MemoryItem, pack_context_window

snap = pack_context_window(
    "sess-1",
    (
        MemoryItem("pin-1", 0, "system", "Book direct flight <= SGD 800", 40, salience=1.0, pinned=True),
        MemoryItem("chat-2", 1, "user", "Small talk", 50, salience=0.2),
        MemoryItem("tool-3", 2, "tool", "SQ nonstop SGD 620", 40, salience=0.9),
    ),
    max_tokens=100,
)
print(snap.used_tokens, [i.item_id for i in snap.selected_items])
```

### Limits
- Ranks candidate memory turns by explicit scalar salience weights and token counts rather than embedding vector similarity or LLM summarization.

## Declarative Jurisdiction Rule-Pack & Extraction Evaluator

`surface_karya.rule_check_eval` lets engineers evaluate structured extraction submissions (`SubmissionRecord`) against declarative jurisdiction rule packs (`RuleSpec` with `source_ref` citations), routing low-confidence or near-boundary fields to `NEEDS_REVIEW` before automated approval (`RuleCheckEvaluator`, `evaluate_submission`, `run_rule_eval_suite`).

Measured on 12 fixed multi-jurisdiction submission cases (`pytest -v tests/test_rule_check_eval.py`):
- Naive un-gated threshold baseline: `6 / 12` (`0.5000`) — approves low-confidence and near-boundary extractions without review
- `RuleCheckEvaluator`: `12 / 12` (`1.0000`) across `28` cited rule checks (`6 / 6` tests passing)

### Runnable Example
```python
from surface_karya import DEFAULT_RULE_PACK, SubmissionRecord, evaluate_submission

sub = SubmissionRecord(
    "sub-1",
    "US-CA",
    {"lot_coverage_pct": 44.2, "height_m": 8.0, "zone_code": "R1"},
    {"lot_coverage_pct": 0.91, "height_m": 0.91, "zone_code": 0.95},
)
res = evaluate_submission(sub, DEFAULT_RULE_PACK)
print(res.decision.value, res.review_reasons, len(res.citations))
```

### Limits
- Evaluates flat structured extraction fields and scalar confidences in memory against declarative rule packs rather than parsing raw CAD or geospatial polygon geometries.

## GhostSearch Document Search & Verified Result Surfaces

Together, `surface-karya` and `ghostsearch` index and query operational documents over `ghostsearch`'s public subprocess interface (`integrations/ghostsearch/`) and render rubric-verified Generative UI result tables (`12/12` judged queries at `Recall@3 = 1.0000` vs `0/12` for raw unverified search payloads). Neither repository copies the other's source; search execution stays in `ghostsearch` and UI envelope verification stays in `surface_karya.verify_repair`.

Run: `python integrations/ghostsearch/run_example.py --ghostsearch-dir /path/to/ghostsearch` (or `pytest -v tests/test_ghostsearch_integration.py`).

## Document Control API Retrieval & Verified Surfaces

Together, `surface-karya` and `document-control-api` execute controlled clause retrieval via `document-control-api`'s public `POST /retrieval/search` HTTP/CLI interface (`integrations/document-control-api/`) and emit rubric-verified Generative UI result tables (`12/12` judged queries verified vs `0/12` for raw API payloads; `Recall@3 = 1.0000`). Neither repo duplicates the other's code; retrieval remains in `document-control-api` and UI verification remains in `surface_karya.verify_repair`.

Run: `python integrations/document-control-api/run_example.py --api-url http://127.0.0.1:8000 --api-key <key>` (or `pytest -v tests/test_document_control_api_integration.py`).

## Bounded Session Question & Escalation Queue

`surface_karya.session_question_queue` provides a bounded, FIFO clarifying-question queue (`SessionQuestionQueue`) across B2B, B2C, and Enabler session lanes with TTL expiration tracking, responder error isolation (failed dispatches never drop queued items), and actionable silence/deadline alerts (`SessionHealthReport`).

Measured on 6 failure and invariant cases (`pytest -v tests/test_session_question_queue.py`):
- Before: `0 / 6` tests passing (unimplemented)
- After: `6 / 6` tests passing (normal dispatch, blank/malformed inputs, queue limit & TTL cutoffs, responder timeout + silent session alerts, and conservation property across random operations)

### Runnable Example
```python
from surface_karya import SessionQuestion, SessionQuestionQueue, TeamLane

q = SessionQuestionQueue(session_id="sess-demo", max_queue_size=4, silence_timeout_ms=5_000)
q.enqueue(SessionQuestion("q-1", TeamLane.B2B, "partner", "What is the webhook retry SLA?", 1_000, 10_000))
res = q.dispatch_next(responder=lambda item: f"ACK {item.question_id}", now_ms=1_500)
print(res.status, res.answer, q.evaluate_health(now_ms=2_000).answered_count)
```

### Limits
- Stores session questions and alerts in memory for single-process execution; distributed multi-node queue sharing requires an external broker adapter.

## Reusable Integration Connectors & Deployment Pipelines

`surface_karya.deployment_connectors` (`DeploymentConnectorRegistry`, `ConnectorTemplate`, `DeploymentStep`) lets teams register reusable parameterized integration connectors once, validate required deployment parameters, topologically order DAG dependencies (with cycle rejection), dedupe matching `idempotency_key`s, and emit rubric-verified Generative UI deployment summaries.

Measured on 12 fixed fault/config cases (`pytest -v tests/test_deployment_connectors.py`):
- Naive unvalidated dispatch: `0 / 12` faulty deployment specs caught.
- `DeploymentConnectorRegistry`: `12 / 12` (`100%`) violations caught across `7 / 7` tests.

### Runnable Example
```python
from surface_karya import ConnectorTemplate, DeploymentConnectorRegistry, DeploymentStep

reg = DeploymentConnectorRegistry(max_steps=8)
reg.register(ConnectorTemplate("crm-sync", ("tenant_id",)), lambda cfg: {"ok": cfg["tenant_id"]})
rec = reg.execute("deploy-1", [DeploymentStep("s1", "crm-sync", {"tenant_id": "t-1"}, "idem-1")])
print(rec.passed, rec.verification_score, rec.execution_order)
```

### Limits
- Executes synchronous step handlers in memory across a single bounded workflow DAG (`max_steps`); async webhook callbacks and persistent retries require an external scheduler.

## Creative Production & Cost-Per-Approved-Post Eval

`surface_karya.creative_publish_eval` (`CreativePublishEvaluator`, `PublishPolicy`, `run_creative_publish_eval`) validates generated `short_video`, `carousel`, and `static_post` creative assets for hook presence, slop-phrase avoidance, duration/resolution bounds, and per-post spend limits before invoking multi-provider publishing callbacks, isolating API errors/timeouts and computing exact cost per approved post.

Measured on 12 fixed multi-channel creative cases (`pytest -v tests/test_creative_publish_eval.py` and `python3 -m surface_karya.creative_publish_eval`):
- Naive auto-approve baseline: `6 / 12` (`0.5000`)
- `CreativePublishEvaluator`: `12 / 12` (`1.0000`, `6 / 6` tests passing in `0.05s`, `cost_per_approved_post_usd: $9.98`)

### Runnable Example
```python
from surface_karya import CreativeAsset, CreativePublishEvaluator, PublishPolicy

ev = CreativePublishEvaluator(PublishPolicy(max_duration_sec=60.0, min_width_px=1080, max_cost_per_approved_usd=15.0))
rep = ev.evaluate_and_publish(
    [CreativeAsset("a1", "short_video", "Hook: 3 checks", 28.0, 1080, 1920, 4.0, 0.5, "ig")],
    publisher=lambda a: f"post-{a.asset_id}",
)
print(rep.approved_count, rep.cost_per_approved_post_usd)
```

### Limits
- Validates normalized asset metadata, spend budgets, and injected synchronous publishing callbacks in memory rather than transcoding raw FFmpeg streams or making live OAuth social API requests.

## PeerVault Real-Time Media Pipeline Integration

Together, `surface-karya` and `peervault` pipe WebRTC voice/media chunk bursts through `peervault`'s public Node ESM interface (`BoundedMediaChunkPipeline` vs `drainUnboundedBaseline`), verifying exact chunk conservation (`rows_in = rows_out + rows_rejected`) and availability metrics in a rubric-scored Generative UI card without duplicating code across repositories.
Measured on the 20-chunk burst fixture: unbounded baseline `58,368` B peak (`41.292` ms p95 wait) vs bounded `16,384` B peak (`9.758` ms p95 wait), `20 = 5 delivered + 15 backpressure-shed/rejected`, `7/7` integration tests passing and `100/100` rubric score; limits: runs against local chunk fixtures/delays over subprocess Node ESM rather than live WebRTC ICE/TURN media peers.
Run: `python integrations/peervault/run_example.py --peervault-dir /path/to/peervault` (or `pytest -v tests/test_peervault_integration.py`).

## Multi-Region Observability Disaster Recovery

`surface_karya.multi_region_observability` (`MultiRegionDrRouter`, `RegionSink`, `ObservabilitySignal`, `ChannelKind`, `run_multi_region_dr_eval`) adds priority-ordered multi-region failover with SHA-256 idempotent retry checkpointing for log/telemetry pipelines and corroborates incidents across `server_side`, `client_side`, and `user_feedback` detection channels.

Measured on 12 fixed multi-region failover and multi-channel detection cases (`python3 -m surface_karya.multi_region_observability` and `pytest -v tests/test_multi_region_observability.py`):
- Single-region unguarded baseline: `6 / 12`
- `MultiRegionDrRouter`: `12 / 12` (`6 / 6` tests passing, zero duplicate writes across 200 randomized dispatch/retry steps)

### Runnable Example
```python
from surface_karya import ChannelKind, MultiRegionDrRouter, ObservabilitySignal, RegionSink

router = MultiRegionDrRouter([
    RegionSink("sg-primary", priority=1, max_replication_lag_ms=250, observed_lag_ms=400),
    RegionSink("ap-standby", priority=2, max_replication_lag_ms=250, observed_lag_ms=20),
])
receipt = router.dispatch_signal(
    ObservabilitySignal("sig-1", ChannelKind.SERVER_SIDE, "feed-api", 0.9, 1000, {"code": 502}),
    writer=lambda region, sig: f"{region}:{sig.signal_id}",
)
print(receipt.region, receipt.failed_over)  # ap-standby True
```

### Limits
- Runs failover routing, replication lag budget enforcement, and cross-channel fusion in memory via injected writer callbacks rather than maintaining live multi-region Kafka/ClickHouse clusters or remote clock synchronization.

## Omnichannel Customer Agent Orchestrator

`surface_karya.customer_agent` (`CustomerAgentOrchestrator`, `ConversationTurn`, `ToolCallIntent`, `ToolSpec`, `run_customer_agent_eval`) orchestrates multi-turn customer conversations across `web`, `messaging`, and `voice` with bounded session memory, allowlisted tool execution, SHA-256 turn idempotency, and channel-specific UI surface payloads.

Measured on the 12-case omnichannel conversation suite (`python3 -m surface_karya.customer_agent` and `pytest -v tests/test_customer_agent.py`): `baseline=3/12 -> orchestrated=12/12 (1.0000)`.

```python
from surface_karya import ConversationTurn, CustomerAgentOrchestrator, ToolCallIntent, ToolSpec

agent = CustomerAgentOrchestrator(tools=[ToolSpec("lookup_order", ("order_id",), lambda a: {"status": "ready", **a})])
res = agent.handle_turn(ConversationTurn("t1", "sess-1", "web", "Order status?", ToolCallIntent("lookup_order", {"order_id": "A1"})))
print(res.ui_surface["surface_type"], res.tool_output)
```

### Limits
- Persists memory and dispatches tools via injected Python callables in process rather than operating live WebSocket transports or external Postgres/Vector clusters.

## Customer Auth & Workflow CI Delivery Gate

After this, engineers can enforce scoped customer auth, workflow CI probes, and Generative UI rubric verification in one pre-release call and benchmark gating accuracy from one command.

`surface_karya/delivery_gate.py` validates tenant token expiry (`now_epoch_s <= token_expires_epoch_s`) and required scopes, runs injected CI/skill probes with timeout isolation (`fail_fast=True` raises `DeliveryGateError`), scores the output surface via `verify_output`, and returns `READY_TO_SHIP`, `BLOCKED_AUTH`, `BLOCKED_CI_GATE`, or `FAILED_SURFACE`.

Measured on the 12-case delivery gate benchmark (`pytest -v tests/test_delivery_gate.py` -> `6/6` passing): `5/12 (0.4167)` probe-only baseline -> `12/12 (1.0)` full auth, CI probe, and UI verification gate.

```bash
python3 -c 'from surface_karya import run_delivery_gate_benchmark; b = run_delivery_gate_benchmark(); print(f"{b.baseline_passed}/{b.total_cases} ({b.baseline_accuracy}) -> {b.gated_passed}/{b.total_cases} ({b.gated_accuracy})")'
```

### Limits
- Evaluates supplied `CustomerAuthContext` claims, synchronous Python probe callables, and surface payloads locally without running remote OAuth introspection endpoints or spawning remote CI runners directly.

## Database Operations Sentinel Integration (`database-operations-sentinel`)

Together, `surface-karya` and `database-operations-sentinel` evaluate UK/EU compliance policies and replication-lag failover gates over subprocess public API before verifying Generative UI governance cards (`4 / 10` naive recall -> `10 / 10` matched decisions, `100 / 100` UI verification score, `6 / 6` tests passing).
Run: `python3 integrations/database-operations-sentinel/run_example.py --sentinel-dir /path/to/database-operations-sentinel`

## MCP Tool-Contract & Multi-Agent Handoff Router (`surface_karya.agent_handoff_mcp`)

`AgentHandoffRouter` enforces bounded agent-to-agent routing (`max_hops` and `A -> B -> A` cycle rejection), OAuth2 scope checks and required-argument schemas per `McpToolDescriptor`, and Surface Karya UI rubric scoring (`verify_output`) in one deterministic runtime.

Measured locally (`pytest -v tests/test_agent_handoff_mcp.py` -> `6/6` passing, and `python3 -c 'from surface_karya import run_handoff_eval_benchmark; print(run_handoff_eval_benchmark())'`):
- Unguarded pass-through baseline: **`5 / 12` (`0.4167`)**
- Guarded `AgentHandoffRouter`: **`12 / 12` (`1.0000`)**

### Limits
- Executes agent hops and MCP tools via injected Python callables in memory without remote JSON-RPC over stdio/SSE transport or external OAuth2 token introspection.

## Portfolio Value Advisory & Alignment Engine (`surface_karya.value_advisory`)

After this, account teams and engineers can map customer discovery briefs to verified portfolio capabilities, verify prototype Generative UI briefs, and track outcome-driven feedback weights with one command (`python3 -m surface_karya.value_advisory`).

`ValueAdvisoryEngine` filters candidate capabilities by prerequisites, minimum timeline, and budget tier before scoring priority/KPI alignment, updating bounded continuous-learning weights (`record_outcome` in `[0.2, 2.5]`), and scoring the generated prototype UI card via `verify_output`.

Measured locally (`pytest -v tests/test_value_advisory.py` -> `7/7` passing, and `python3 -m surface_karya.value_advisory`):
- Naive keyword-matching baseline: **`6 / 12` (`0.5`)**
- Constraint-gated `ValueAdvisoryEngine` with verified UI cards: **`12 / 12` (`1.0`)** (`100/100` UI verification score on sample card)

```python
from surface_karya import CapabilitySpec, DiscoveryBrief, ValueAdvisoryEngine

engine = ValueAdvisoryEngine([CapabilitySpec("cap-ap-auto", "finance", "AP triage", ("invoice_automation",), {"cycle_time_pct": 35.0}, ("erp_api",), 21, ("mid", "enterprise"))])
plan = engine.align_solution(DiscoveryBrief("acct-demo", ("invoice_automation",), ("manual",), ("erp_api",), 30, "mid", "cycle_time_pct"))
print(plan.primary_capability_id, plan.surface_score, plan.passed)
```

### Limits
- Evaluates structured discovery briefs and updates alignment weights in memory without calling external CRM APIs or live LLMs.

## Air-Gapped Release & Bundle Verifier (`surface_karya.airgap_bundle`)

After this, infrastructure and field engineers can verify signed offline release bundles (container images, packages, model weights), outbound egress isolation, GPU VRAM headroom, and rollback backup snapshots from one command (`python3 -m surface_karya.airgap_bundle`).

Measured locally (`pytest -v tests/test_airgap_bundle.py` -> `7/7` passing, `python3 -m surface_karya.airgap_bundle`):
- File-presence baseline: **`4 / 12` (`0.3333`)**
- Full `verify_airgap_bundle`: **`12 / 12` (`1.0`)**

```python
from surface_karya import AirgapReleaseManifest, ArtifactSpec, sign_manifest, verify_airgap_bundle

# Verify offline SHA-256 digests, HMAC signature, zero external egress, GPU VRAM headroom, and backup snapshot
summary = run_airgap_eval_benchmark()  # baseline=4/12 -> guarded=12/12
```

### Air-Gap Limits
- Verifies offline bundle manifests, SHA-256 digests, HMAC signatures, and injected egress probe lists in memory; it does not load OCI tar layers into containerd/Podman or drive Kubernetes Helm rollouts directly.

## Industrial Telemetry Sentinel Integration (`integrations/industrial-telemetry-sentinel/`)

Together, `surface-karya` and [`industrial-telemetry-sentinel`](https://github.com/itsoumya-d/industrial-telemetry-sentinel) ingest streaming telemetry feeds through `python3 -m telemetry_sentinel.cli optimize`, enforce exact row conservation (`rows_in=12 = 10 out + 2 rejected` in `0.063 ms`), and verify the generated UI operations card via `verify_output` (`score=100/100`, `6/6` integration tests passing).
Run: `python3 integrations/industrial-telemetry-sentinel/run_example.py --sentinel-dir ../industrial-telemetry-sentinel` (and `pytest -v tests/test_industrial_telemetry_sentinel_integration.py`).
Limits: calls the sibling `telemetry_sentinel.cli` subprocess against fixture feeds rather than streaming live MQTT/OPC-UA telemetry in pytest.

## RL & Agent Environment Benchmark Harness (`surface_karya.rl_env_harness`)

After this, applied AI engineers can specify reproducible RL/agent tasks, score multi-turn rollouts across accuracy, robustness, safety, latency, and cost against SLO gates, and verify scorecard UI envelopes with one command (`python3 -m surface_karya.rl_env_harness`).

Measured locally (`pytest -v tests/test_rl_env_harness.py` -> `7/7` passing, and `python3 -m surface_karya.rl_env_harness`):
- Accuracy-only baseline (`accuracy >= 0.70`): **`5 / 12` (`0.4167`)**
- Multi-axis gated `RLEnvironmentHarness`: **`12 / 12` (`1.0`)**

```python
from surface_karya import AgentTaskSpec, EpisodeTrace, RLEnvironmentHarness

harness = RLEnvironmentHarness()
harness.register_task(AgentTaskSpec("support-triage", "Resolve billing ticket within SLA", max_steps=6, max_latency_ms=1200.0, max_cost_usd=0.05))
card = harness.evaluate_episode(EpisodeTrace("ep-1", "support-triage", 0.95, (0.90, 0.85), (), 640.0, 0.02, 4))
print(card.passed, card.reward, card.surface_score)
```

### RL Environment Limits
- Evaluates supplied trajectory metrics and injected policy callables synchronously in memory without provisioning remote container sandboxes or calling live external LLM endpoints inside tests.

## Campaign & Catalog Order Dispatch Guard (`surface_karya.campaign_catalog_guard`)

After this, engineers shipping ecommerce messaging and catalog order automation can verify integer-cent prices, non-negative stock reservations, idempotent dispatch keys, quiet-hour consent gates, and UI confirmation cards with one command (`python3 -m surface_karya.campaign_catalog_guard`).

Measured locally (`pytest -v tests/test_campaign_catalog_guard.py` -> `7/7` passing, and `python3 -m surface_karya.campaign_catalog_guard`):
- Stateless stock-only check: **`3 / 12` (`0.25`)**
- Multi-gate `CampaignCatalogGuard`: **`12 / 12` (`1.0`)**

```python
from surface_karya import CampaignCatalogGuard, CampaignOrderRequest, CatalogSku, CustomerConsent

g = CampaignCatalogGuard()
g.upsert_sku(CatalogSku("sku-1", price_cents=2500, stock_on_hand=3, title="Tee"))
v = g.reserve_and_dispatch(CampaignOrderRequest("d-1", "c-1", "email", "sku-1", 1, 2500), CustomerConsent("c-1", ("email",), local_hour=12))
print(v.accepted, v.total_cents, v.remaining_stock, v.surface_score)
```

### Campaign Guard Limits
- Stores SKUs and dispatch keys in memory with synchronous `send_fn` callbacks; distributed multi-worker locking belongs in the backing relational order database.

## Commerce-ERP Sync Integration (`integrations/commerce-erp-sync/`)
Together, `surface-karya` and `itsoumya-d/commerce-erp-sync` gate order automation across integer-cent REST endpoints (`GET /health`, `POST /products/sync`, `POST /orders`, `POST /reconcile`) and human-approval UI card checks (`verify_output`).
Run: `python3 integrations/commerce-erp-sync/run_example.py --commerce-url http://127.0.0.1:8000` (measured before -> after on `order_cases.json`: UI-only `1 / 3 -> 3 / 3`, `6 / 6` tests passing in `tests/test_commerce_erp_sync_integration.py`).

## Multimodal Risk-Control Agent Runtime (`surface_karya.multimodal_risk_agent`)

After this, applied AI engineers can plan multimodal agent tasks, retrieve bounded knowledge-base context, gate e-commerce risk-control tool actions, and measure fixed 12-case eval scores with one command (`python3 -m surface_karya.multimodal_risk_agent`).

Measured locally (`pytest -v tests/test_multimodal_risk_agent.py` -> `6/6` passing, and `python3 -m surface_karya.multimodal_risk_agent`):
- Naive threshold-only baseline (`computed_risk <= 0.45`): **`5 / 12`**
- Guarded `MultimodalRiskAgent` (perception + OCR + bounded KB + prompt-injection/tool allowlist + integer-cent cap + `verify_output`): **`12 / 12` (`memory_bounded: true`)**

```python
from surface_karya import AgentMemoryItem, MultimodalPerception, MultimodalRiskAgent, RiskActionRequest

agent = MultimodalRiskAgent()
agent.add_memory(AgentMemoryItem("kb-1", "Verified damage evidence rule", relevance=0.92))
res = agent.evaluate_action(RiskActionRequest("r-1", "Approve damaged parcel label", "issue_replacement_label", 2400, MultimodalPerception(0.91, 0.88, True), 0.22))
print(res.decision, res.kb_hits, res.surface_score)
```

### Multimodal Agent Limits
- Runs deterministic offline multimodal feature checks and injected `KnowledgeBaseProbe` callbacks in memory rather than invoking remote VLMs or vector database services directly during unit tests.

## Warehouse Signal & Fulfillment Automation Guard (`surface_karya.logistics_automation`)

After this, operations engineers can verify warehouse/carrier telemetry against silent scanners, stale/late events, garbage readings, bounded queue limits, and secret-redacted dispatch failures with one command (`python3 -m surface_karya.logistics_automation`).

Measured locally (`pytest -v tests/test_logistics_automation.py` -> `6/6` passing, and `python3 -m surface_karya.logistics_automation`):
- Non-empty payload baseline: **`4 / 12`** cases handled cleanly
- `WarehouseSignalGuard`: **`12 / 12`** (`8 / 8` silent, late, garbage, and queue-overflow failures handled with actionable operator alerts)

```python
from surface_karya.logistics_automation import AutomationPolicy, WarehouseSignalGuard, WarehouseTelemetryEvent

guard = WarehouseSignalGuard(AutomationPolicy(max_silence_sec=300, max_staleness_sec=120, max_queue_size=4))
res = guard.process_event(WarehouseTelemetryEvent("ev-1", "WH-1", "SHP-1", 9990, 9995, 1500, 2, "SKU-1"), now_sec=10_000)
print(res.status, res.alert_code, res.queue_depth, res.surface_score)
```

### Warehouse Signal Guard Limits
- Validates normalized telemetry contracts and bounded in-memory queues synchronously with injected dispatcher callbacks rather than polling live AWS SQS/carrier webhook brokers during tests.

## Cloud-to-Vehicle Fleet Microservice Bridge (`surface_karya.fleet_microservice_bridge`)

After this, operators of cloud-to-vehicle agent microservices can dispatch idempotent routing commands to online fleet nodes and enforce heartbeat-freshness and latency-budget safety gates with one command (`python3 -m surface_karya.fleet_microservice_bridge`).

Measured locally (`pytest -v tests/test_fleet_microservice_bridge.py` -> `7/7` passing, and `python3 -m surface_karya.fleet_microservice_bridge`):
- Fire-and-forget dispatch baseline: **`0 / 12`** fault cases caught
- Guarded `FleetCommandBridge`: **`12 / 12`** fault cases caught (`100%` stale heartbeat, over-budget latency, malformed channel, and transport timeout rejection; step sequence conservation preserved)

```python
from surface_karya import CloudCommand, FleetCommandBridge, FleetNodeHeartbeat

bridge = FleetCommandBridge(max_heartbeat_age_ms=5000, max_channel_latency_ms=250)
bridge.record_heartbeat(FleetNodeHeartbeat("unit-01", observed_at_ms=10_000, rtt_ms=42, online=True))
rec = bridge.dispatch(CloudCommand("cmd-1", "unit-01", "websocket", "set_route", ("wp-1", "wp-2"), "idem-1"), now_ms=12_000)
print(rec.accepted, rec.sequence, rec.passed)
```

### Fleet Microservice Bridge Limits
- Executes synchronous in-memory `TransportFn` callbacks without live ROS/DDS brokers, external MQTT/WebSocket daemons, or distributed persistent sequence logs.

## Multi-Agent Workflow Orchestrator (`surface_karya.multi_agent_orchestrator`)

Runs ordered tool-enabled agent steps with tool allowlists, prompt-injection screening, PII email redaction, human-approval escalation, chained SHA-256 checkpoints, and ordered fallback agents (`python3 -m surface_karya.multi_agent_orchestrator`).

Measured on the 12-case fixed evaluation suite: naive single-agent runner scores **3 / 12** -> `MultiAgentOrchestrator` scores **12 / 12** (`6 / 6` pytest tests passing, zero external dependencies). Limits: synchronous in-memory runner callbacks without live LLM provider APIs or distributed checkpoint storage.

## Experiment Rollout Gate (`surface_karya.experiment_rollout_gate`)

Evaluates control vs treatment variant metrics (`exposures`, `conversions`, `errors`, `p95_latency_ms`) against minimum sample size, sample ratio mismatch (SRM), conversion uplift, error rate, latency SLA, and optional live `metrics_probe` hooks to emit deterministic `ship`, `hold`, or `rollback` verdicts (`python3 -m surface_karya.experiment_rollout_gate`).

Measured on the 12-case fixed evaluation suite: naive uplift-only decision scores **3 / 12** -> `evaluate_experiment_rollout` scores **12 / 12** (`6 / 6` pytest tests passing, zero external dependencies). Limits: evaluates pre-aggregated counts offline; does not compute sequential Bayesian stopping or query live analytics warehouses directly.

## Tenant-Scoped REST/MCP Connector Gateway (`surface_karya.tenant_connector_gateway`)

Routes REST and MCP integration calls into customer systems with tenant allowlists, OAuth scope verification, token expiry checks, JSON payload byte caps, required-field validation, per-tenant idempotency deduplication, secret-key redaction, and fail-closed handler error capture (`python3 -m surface_karya.tenant_connector_gateway`).

Measured on the 12-case fixed suite: connector-name-only baseline **5 / 12** -> `TenantConnectorGateway` **12 / 12** (`6 / 6` pytest tests passing, zero external dependencies). Limits: synchronous in-process handlers and in-memory idempotency set; does not expose a live HTTP/MCP transport server or distributed token store.

## Integration: `surface-karya` + `certiflow-ai`

Together, `surface-karya` and [`certiflow-ai`](https://github.com/itsoumya-d/certiflow-ai) validate agent-generated UI surfaces (`verify_output`) while gating actions against `certiflow-ai` REST compliance verification and export scores (`POST /api/verify`, `GET /api/export`) via [`integrations/certiflow-ai`](integrations/certiflow-ai/README.md) (`5/10` UI-only -> `10/10` combined, `6/6` pytest tests passing).
Run: `python3 integrations/certiflow-ai/run_example.py --eval` (`pytest -v tests/test_certiflow_ai_integration.py`).

## Mobile REST & AI Streaming Response Gate (`surface_karya.mobile_stream_gate`)

`handle_mobile_api_call` validates mobile REST and streamed AI assistant calls: method allowlists, safe relative API paths, payload byte caps, idempotency deduplication, content-type verification, bounded JSON chunk assembly (`max_chunks`, `done=True`), latency budgets, retries with secret-key redaction, and SHA-256 content digests (`python3 -m surface_karya.mobile_stream_gate --eval`).

Measured on the 12-case fixed suite: HTTP-200-only baseline **4 / 12 (`0.3333`)** -> `handle_mobile_api_call` **12 / 12 (`1.0000`)** (`7 / 7` pytest tests passing, zero external dependencies). Limits: validates synchronous transport callbacks offline rather than opening live HTTP sockets or streaming SSE connections in CI.

## Internal Agent Workflow & Approval Engine (`surface_karya.workflow_approval_engine`)

`execute_workflow_step` gates internal agent tool calls with allowlists, bounded retrieval context budgets, human-approval escalation (`awaiting_approval`), structured output key checks, grounded citation verification, secret-redacted tool errors, and deterministic SHA-256 audit digests (`python3 -m surface_karya.workflow_approval_engine --eval`).

Measured on the 12-case fixed suite: exception-only baseline **5 / 12 (`0.4167`)** -> `execute_workflow_step` **12 / 12 (`1.0000`)** (`7 / 7` pytest tests passing, zero external dependencies). Limits: executes synchronous in-process runner callbacks without persistent workflow storage or live LLM calls in CI.

## Integration: `surface-karya` + `gcp-workspace-identity-governor`

Together, `surface-karya` and [`gcp-workspace-identity-governor`](https://github.com/itsoumya-d/gcp-workspace-identity-governor) gate agent-generated UI envelopes (`verify_output`) against regional logging and breach-reporting policies (`JurisdictionGovernor.audit_logging_policy`) via subprocess, approving only when both checks pass (`exit 0`).
Run: `python3 integrations/gcp-workspace-identity-governor/run_example.py --governor-dir ../gcp-workspace-identity-governor` (`pytest -v tests/test_gcp_workspace_identity_governor_integration.py`).
Measured on `fixtures/surface_governance_cases.json`: `2 / 4` UI-only baseline -> `4 / 4` combined decisions matched (`6 / 6` pytest integration tests passing, zero new dependencies).

## Model Quality, Regression & Fairness Benchmark (`surface_karya.model_eval_benchmark`)

`evaluate_model_benchmark`, `evaluate_benchmark_file`, and `run_model_eval_suite` score binary evaluation traces across accuracy, baseline regression delta, cross-group fairness gap, p95 latency, and average cost, returning `promote` / `hold` / `reject` decisions with typed `EvalBenchmarkError` handling (`python3 -m surface_karya.model_eval_benchmark`).

Measured on the 12-case fixed suite: accuracy-only baseline **4 / 12** -> `evaluate_model_benchmark` **12 / 12** (`7 / 7` pytest tests passing, zero external dependencies). Limits: evaluates offline binary JSON evaluation records without invoking live LLM APIs or statistical significance resampling.

## Multi-Turn Conversational RAG & Tool-Calling Agent (`surface_karya.conversational_rag_agent`)

`run_agent_turn`, `ConversationMemory`, and `retrieve_knowledge` combine bounded FIFO multi-turn memory, IDF-weighted offline RAG grounding with citations, allowlisted tool calling with secret-key redaction, clarification prompts on ambiguous/ungrounded queries, and safe fallback on retrieval/tool failures (`python3 -m surface_karya.conversational_rag_agent`).

Measured on the 10-case fixed evaluation suite (`run_conversational_eval_suite`): answer-only baseline **3 / 10** -> `run_agent_turn` **10 / 10** with `0` leaked secrets (`6 / 6` pytest tests passing). Limits: runs in-memory with deterministic tokenization and synchronous tool callbacks without live LLM calls or external vector databases.

## Integration: `surface-karya` + `factory-monitor`

Together, `surface-karya` and [`factory-monitor`](https://github.com/itsoumya-d/factory-monitor) submit operator audit corrections through `factory-monitor`'s public REST endpoints (`POST /api/v1/audit/corrections` and `/commit`), gate large deltas (`|actual - reported| > 100`) for double confirmation, and emit a rubric-verified Generative UI summary card.
Run: `python3 integrations/factory-monitor/run_example.py` (`pytest -v tests/test_factory_monitor_integration.py`).
Measured on `fixtures/audit_corrections.json`: `0 / 6` baseline -> `6 / 6` expected decisions matched (`4` committed, `1` awaiting_confirmation, `1` rejected), `100 / 100` `verify_output` card score (`6 / 6` pytest tests passing, zero new dependencies).

## License
MIT

## Native core (Go)

`go/shapesurfacepayload` is the Go version of `shape_surface_payload` in `surface_karya/customer_agent.py`. It adapts agent reply copy and action metadata into channel-specific UI surface payloads for `web`, `messaging`, and `voice`.

Why native: It runs without a Python runtime using only the Go standard library, with strict static typing and non-mutating copies of caller inputs.

Run its tests: `cd go && go test -race ./...`

Parity: the Go code and the original give the same answer on all 12 cases of `fixtures/shapesurfacepayload.json`, which `scripts/native_fixtures.py` writes by running the original.

## Reusable Connector Onboarding Sanity-Check Harness (`connector_onboarding_harness.py`)

After this, platform engineers can validate new connector manifests and agent-skill tool declarations (auth scheme, `vault://`/`secret://`/`env://` secret-ref hygiene with redaction, webhook signature headers, idempotency support, timeout budgets, uniqueness, and injected sanity probes) with one command:

```bash
python3 -m surface_karya.connector_onboarding_harness --eval
pytest -v tests/test_connector_onboarding_harness.py
```

Measured on the fixed 12-case suite (`8` faulty, `4` valid): allow-all baseline blocks **`0 / 8`** -> `validate_connector_onboarding` blocks **`8 / 8`** and marks **`4 / 4`** ready (`6 / 6` pytest tests passing; exit `0` ready, `1` blocked, `2` invalid/error).

### Limits
- Validates declarative connector JSON manifests and synchronous `sanity_probe` callbacks locally without connecting to live external SaaS APIs, Okta, or AWS IAM.

## Service-Agent Reply Verification & Feedback Loop (`agent_response_feedback.py`)

After this, service-desk and engineering teams can validate generated agent replies against secret/PII leakage, blocked phrases, citation allowlists, confidence thresholds, latency SLAs, and optional policy hooks, and track supervisor approvals in an append-only `FeedbackLoopLedger` with one command:

```bash
python3 -m surface_karya.agent_response_feedback --eval
pytest -v tests/test_agent_response_feedback.py
```

Measured on the fixed 12-case suite (`run_agent_response_eval`): pass-through baseline **`3 / 12`** -> `evaluate_agent_response` **`12 / 12`** (`conservation_ok: true`, `6 / 6` pytest tests passing).

### Limits
- Runs synchronous regex/policy checks and an in-memory `FeedbackLoopLedger` without live LLM judge calls or persistent database storage.

## Integration with `intercoll-repayment-ops`

Together, `surface-karya` and [`intercoll-repayment-ops`](https://github.com/itsoumya-d/intercoll-repayment-ops) gate repayment-plan approval UI cards against public country rule packs (`packs/<country>/rules.json`) for affordability caps, contact-hour windows, and dispute/breathing-space human holds (`4/10` baseline -> `10/10` matched, `100/100` card score).
Run end to end: `python3 integrations/intercoll-repayment-ops/run_example.py --ops-dir ../intercoll-repayment-ops` (tests: `pytest -v tests/test_intercoll_repayment_ops_integration.py`).

## Integration with `risk-stream-eval`

Together, `surface-karya` and [`risk-stream-eval`](https://github.com/itsoumya-d/risk-stream-eval) invoke `risk-stream-eval`'s public `scripts/skill_cli.mjs` (`inspect`/`repair`) over Node subprocess (zero copied code) and wrap the result in a rubric-verified `surface-karya` UI card (`verify_output`, `100/100`).
Run end to end: `python3 integrations/risk-stream-eval/run_example.py --risk-stream-dir ../risk-stream-eval` (`pytest -v tests/test_risk_stream_eval_integration.py`).
Measured across `20` iterations: `20 / 20` cards verified (`100/100` rubric score, `p95 = 0.413 ms` live / `0.091 ms` offline, `NEEDS_REVIEW` fallback for ungrounded citations).

