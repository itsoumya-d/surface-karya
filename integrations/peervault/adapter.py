"""Subprocess Node ESM adapter connecting surface-karya to peervault's public SDK."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional

from surface_karya.availability_monitor import (
    ProbeStatus,
    ProductionAvailabilityMonitor,
    ServiceEndpoint,
)
from surface_karya.verify_repair import verify_output


class PeerVaultAdapterError(RuntimeError):
    """Raised when peervault cannot be resolved, executed, or parsed."""


_NODE_PIPELINE_BRIDGE = r"""
import fs from "node:fs";
import { pathToFileURL } from "node:url";

const entryPath = process.argv[1];
const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const mod = await import(pathToFileURL(entryPath).href);

const { BoundedMediaChunkPipeline, drainUnboundedBaseline } = mod;
if (typeof BoundedMediaChunkPipeline !== "function" || typeof drainUnboundedBaseline !== "function") {
  console.error("peervault entry missing BoundedMediaChunkPipeline or drainUnboundedBaseline");
  process.exit(2);
}

const opts = payload.options || {};
const sinkDelayMs = Number(opts.sinkDelayMs ?? 1.0);
const sink = async () => {
  if (sinkDelayMs > 0) {
    await new Promise((r) => setTimeout(r, sinkDelayMs));
  }
};

const chunks = (payload.chunks || []).map((c) => ({
  sequence: c.sequence,
  kind: c.kind,
  keyframe: Boolean(c.keyframe),
  ptsMs: Number(c.ptsMs),
  durationMs: Number(c.durationMs),
  payload: new Uint8Array(Number(c.payloadBytes)),
}));

const baseline = await drainUnboundedBaseline(chunks, sink);

const pipelineOpts = {
  maxBufferedBytes: Number(opts.maxBufferedBytes ?? 16384),
  highWaterBytes: Number(opts.highWaterBytes ?? 12288),
  lowWaterBytes: Number(opts.lowWaterBytes ?? 4096),
  maxChunkBytes: Number(opts.maxChunkBytes ?? 16384),
  overloadPolicy: opts.overloadPolicy ?? "drop-oldest-non-keyframe",
  sinkTimeoutMs: Number(opts.sinkTimeoutMs ?? 500),
};

const pipeline = new BoundedMediaChunkPipeline(pipelineOpts, sink);
const t0 = performance.now();
const pending = chunks.map((chunk) =>
  pipeline.submit(chunk).then(
    (outcome) => ({ ok: true, keyframe: chunk.keyframe, outcome }),
    (err) => ({ ok: false, keyframe: chunk.keyframe, error: err?.name || String(err) })
  )
);
const outcomes = await Promise.all(pending);
const elapsedMs = performance.now() - t0;
const stats = pipeline.stats();

const keyframeDelivered = outcomes.filter((o) => o.ok && o.outcome.delivered && o.keyframe).length;
const rowsIn = chunks.length;
const rowsOut = Number(stats.delivered);
const rowsRejected = Number(stats.droppedBackpressure) + Number(stats.rejectedBackpressure) + Number(stats.timedOut) + Number(stats.failed);

console.log(JSON.stringify({
  rows_in: rowsIn,
  rows_out: rowsOut,
  rows_rejected: rowsRejected,
  delivered: Number(stats.delivered),
  dropped_backpressure: Number(stats.droppedBackpressure),
  rejected_backpressure: Number(stats.rejectedBackpressure),
  timed_out: Number(stats.timedOut),
  failed: Number(stats.failed),
  baseline_peak_buffered_bytes: Number(baseline.peakBufferedBytes),
  baseline_p95_wait_ms: Number(Number(baseline.p95WaitMs).toFixed(3)),
  bounded_peak_buffered_bytes: Number(stats.peakBufferedBytes),
  bounded_p95_wait_ms: Number(Number(stats.p95WaitMs).toFixed(3)),
  buffered_bytes_end: Number(stats.bufferedBytes),
  elapsed_ms: Number(elapsedMs.toFixed(3)),
  keyframe_delivered: keyframeDelivered,
  chunk_outcomes: outcomes.map((o) => ({
    delivered: Boolean(o.ok && o.outcome.delivered),
    wait_ms: Number((o.ok ? o.outcome.waitMs : 0).toFixed(3)),
    timed_out: !o.ok && String(o.error || "").includes("Timeout"),
  })),
}));
"""


def _resolve_peervault_entry(peervault_dir: Optional[Path]) -> Path:
    candidate = peervault_dir
    if candidate is None:
        env_path = os.environ.get("PEERVAULT_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is None:
        raise PeerVaultAdapterError(
            "peervault directory not provided (pass peervault_dir or set PEERVAULT_DIR)"
        )
    if not candidate.is_dir():
        raise PeerVaultAdapterError(f"peervault directory does not exist: {candidate}")

    for rel in (Path("sdk/dist/index.mjs"), Path("dist/index.mjs")):
        entry = candidate / rel
        if entry.is_file():
            return entry
    raise PeerVaultAdapterError(
        f"No built ESM entry (sdk/dist/index.mjs or dist/index.mjs) found in {candidate}"
    )


def _validate_media_fixture(fixture_data: Dict[str, Any]) -> None:
    if not isinstance(fixture_data, dict):
        raise ValueError("Fixture payload must be a JSON object")
    chunks = fixture_data.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("Fixture payload requires a non-empty 'chunks' list")
    valid_kinds = {"video", "audio", "metadata"}
    for idx, chunk in enumerate(chunks):
        if not isinstance(chunk, dict):
            raise ValueError(f"Chunk at index {idx} must be a JSON object")
        if chunk.get("kind") not in valid_kinds:
            raise ValueError(f"Chunk {idx} has invalid kind: {chunk.get('kind')}")
        if not isinstance(chunk.get("payloadBytes"), int) or chunk["payloadBytes"] <= 0:
            raise ValueError(f"Chunk {idx} requires positive integer 'payloadBytes'")


def run_media_pipeline_check(
    peervault_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Execute peervault's baseline and bounded media pipelines via Node ESM subprocess."""
    _validate_media_fixture(fixture_data)
    entry_path = _resolve_peervault_entry(peervault_dir)
    node_bin = shutil.which("node")
    if not node_bin:
        raise PeerVaultAdapterError("node binary not found on PATH for peervault invocation")

    bridge_input = {
        "options": fixture_data.get("options") or {},
        "chunks": fixture_data["chunks"],
    }

    try:
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", _NODE_PIPELINE_BRIDGE, str(entry_path)],
            input=json.dumps(bridge_input),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise PeerVaultAdapterError(
            f"peervault execution timed out after {timeout_seconds}s"
        ) from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise PeerVaultAdapterError(f"peervault execution failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PeerVaultAdapterError(f"Malformed JSON from peervault bridge: {exc}") from exc

    required = (
        "rows_in",
        "rows_out",
        "rows_rejected",
        "delivered",
        "dropped_backpressure",
        "rejected_backpressure",
        "timed_out",
        "failed",
    )
    if not isinstance(parsed, dict) or any(k not in parsed for k in required):
        raise PeerVaultAdapterError("Unexpected response shape from peervault bridge")

    accounted = (
        parsed["delivered"]
        + parsed["dropped_backpressure"]
        + parsed["rejected_backpressure"]
        + parsed["timed_out"]
        + parsed["failed"]
    )
    if parsed["rows_in"] != accounted or parsed["rows_in"] != parsed["rows_out"] + parsed["rows_rejected"]:
        raise PeerVaultAdapterError(
            f"Row conservation violated: in={parsed['rows_in']} vs accounted={accounted}"
        )
    return parsed


def _record_availability(fixture_data: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
    monitor = ProductionAvailabilityMonitor()
    service_id = str(fixture_data.get("service_id") or "peervault-media-gateway")
    service_url = str(fixture_data.get("service_url") or "https://relay.internal/media")
    monitor.register_endpoint(
        ServiceEndpoint(name=service_id, url=service_url, target_sla_percent=99.0, max_p99_latency_ms=500.0)
    )
    outcomes: List[Dict[str, Any]] = result.pop("chunk_outcomes", [])
    base_ts = 1700000000.0
    for idx, item in enumerate(outcomes):
        if item.get("delivered"):
            status = ProbeStatus.HEALTHY
        elif item.get("timed_out"):
            status = ProbeStatus.UNAVAILABLE
        else:
            status = ProbeStatus.DEGRADED
        monitor.record_probe(service_id, status, max(0.0, float(item.get("wait_ms", 0.0))), base_ts + idx)

    metrics = monitor.evaluate_availability(service_id)
    return {
        "availability_pct": metrics.availability_percentage,
        "p95_monitor_latency_ms": round(metrics.p95_latency_ms, 3),
        "active_incident": metrics.active_incident.value if metrics.active_incident else None,
    }


def build_verified_media_surface(
    fixture_path: Path,
    peervault_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run PeerVault media telemetry and verify the rendered Generative UI card."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc

    t0 = time.perf_counter()
    pipeline_metrics = run_media_pipeline_check(peervault_dir, fixture_data)
    avail_metrics = _record_availability(fixture_data, pipeline_metrics)
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    props = {**pipeline_metrics, **avail_metrics, "adapter_elapsed_ms": total_ms}
    clean_run = (
        pipeline_metrics["rejected_backpressure"] == 0
        and pipeline_metrics["timed_out"] == 0
        and pipeline_metrics["failed"] == 0
    )
    surface_payload: Dict[str, Any] = {
        "surface_id": str(fixture_data.get("surface_id", "peervault-media-surface")),
        "component_type": "card",
        "title": str(fixture_data.get("title", "PeerVault Media Pipeline Telemetry")).strip()
        or "PeerVault Media Pipeline Telemetry",
        "status": "ready" if clean_run else "degraded",
        "confidence_score": 1.0,
        "props": props,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {
        "surface": surface_payload,
        "verification": asdict(verification),
    }
