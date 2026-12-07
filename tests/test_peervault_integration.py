"""Integration tests combining surface-karya with peervault media pipeline."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION_DIR = ROOT / "integrations" / "peervault"
FIXTURE_PATH = INTEGRATION_DIR / "fixtures" / "media_session_batch.json"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node binary required for peervault ESM integration",
)


def _load_adapter():
    adapter_file = INTEGRATION_DIR / "adapter.py"
    assert adapter_file.is_file(), f"Missing adapter module: {adapter_file}"
    spec = importlib.util.spec_from_file_location("peervault_adapter", adapter_file)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_peervault_esm(tmp_path: Path, broken_mode: str = "") -> Path:
    """Create a minimal ESM harness exposing peervault's public media-chunk-pipeline symbols."""
    dist_dir = tmp_path / "sdk" / "dist"
    dist_dir.mkdir(parents=True)
    if broken_mode == "malformed_stdout":
        code = """
export function measureP95LatencyMs() { return 0; }
export async function drainUnboundedBaseline() {
  console.log("NOT-JSON");
  process.exit(0);
}
export class BoundedMediaChunkPipeline {
  constructor() {}
}
"""
    else:
        # Mirrors the exact public interface & conservation math of itsoumya-d/peervault/sdk/src/media-chunk-pipeline.ts
        code = """
export class MediaChunkValidationError extends Error {}
export class PipelineBackpressureError extends Error {}
export class SinkDeliveryError extends Error {}

export function measureP95LatencyMs(samples) {
  if (!samples || samples.length === 0) return 0;
  const sorted = [...samples].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil(0.95 * sorted.length) - 1));
  return sorted[idx];
}

export async function drainUnboundedBaseline(chunks, sink) {
  const waitSamples = [];
  let bufferedBytes = chunks.reduce((sum, c) => sum + c.payload.byteLength, 0);
  const peakBufferedBytes = bufferedBytes;
  const enqueuedAt = performance.now();
  let delivered = 0;
  for (const chunk of chunks) {
    waitSamples.push(performance.now() - enqueuedAt);
    await sink(chunk);
    bufferedBytes -= chunk.payload.byteLength;
    delivered++;
  }
  return { delivered, peakBufferedBytes, p95WaitMs: measureP95LatencyMs(waitSamples) };
}

export class BoundedMediaChunkPipeline {
  constructor(options, sink) {
    this.maxBufferedBytes = Math.floor(options.maxBufferedBytes ?? 65536);
    this.highWaterBytes = Math.max(1, Math.min(this.maxBufferedBytes, Math.floor(options.highWaterBytes ?? this.maxBufferedBytes * 0.8)));
    this.lowWaterBytes = Math.max(0, Math.min(this.highWaterBytes, Math.floor(options.lowWaterBytes ?? this.maxBufferedBytes * 0.4)));
    this.overloadPolicy = options.overloadPolicy ?? "reject";
    this.sink = sink;
    this.queue = [];
    this.waitSamplesMs = [];
    this.pumping = false;
    this.bufferedBytes = 0;
    this.peakBufferedBytes = 0;
    this.delivered = 0;
    this.droppedBackpressure = 0;
    this.rejectedBackpressure = 0;
    this.timedOut = 0;
    this.failed = 0;
  }

  stats() {
    return {
      bufferedBytes: this.bufferedBytes,
      peakBufferedBytes: this.peakBufferedBytes,
      queuedCount: this.queue.length,
      delivered: this.delivered,
      droppedBackpressure: this.droppedBackpressure,
      rejectedBackpressure: this.rejectedBackpressure,
      timedOut: this.timedOut,
      failed: this.failed,
      p95WaitMs: measureP95LatencyMs(this.waitSamplesMs),
    };
  }

  submit(chunk) {
    const bytes = chunk.payload.byteLength;
    if (this.bufferedBytes + bytes > this.maxBufferedBytes) {
      if (this.overloadPolicy === "drop-oldest-non-keyframe") {
        let freed = 0;
        const needed = this.bufferedBytes + bytes - this.maxBufferedBytes;
        for (let i = 0; i < this.queue.length && freed < needed; ) {
          const item = this.queue[i];
          if (item.chunk.keyframe) {
            i++;
            continue;
          }
          this.queue.splice(i, 1);
          this.bufferedBytes -= item.bytes;
          freed += item.bytes;
          this.droppedBackpressure++;
          item.resolve({
            sequence: item.chunk.sequence,
            delivered: false,
            waitMs: performance.now() - item.enqueuedAt,
            droppedReason: "backpressure-eviction",
          });
        }
      }
      if (this.bufferedBytes + bytes > this.maxBufferedBytes) {
        this.rejectedBackpressure++;
        return Promise.reject(new PipelineBackpressureError("Buffer capacity exceeded"));
      }
    }
    return new Promise((resolve, reject) => {
      this.queue.push({ chunk, bytes, enqueuedAt: performance.now(), resolve, reject });
      this.bufferedBytes += bytes;
      if (this.bufferedBytes > this.peakBufferedBytes) {
        this.peakBufferedBytes = this.bufferedBytes;
      }
      if (!this.pumping) {
        this.pumping = true;
        queueMicrotask(() => void this.pump());
      }
    });
  }

  async pump() {
    try {
      while (this.queue.length > 0) {
        const item = this.queue.shift();
        const waitMs = performance.now() - item.enqueuedAt;
        try {
          await this.sink(item.chunk);
          this.waitSamplesMs.push(waitMs);
          this.delivered++;
          this.bufferedBytes = Math.max(0, this.bufferedBytes - item.bytes);
          item.resolve({ sequence: item.chunk.sequence, delivered: true, waitMs });
        } catch (err) {
          this.failed++;
          this.bufferedBytes = Math.max(0, this.bufferedBytes - item.bytes);
          item.reject(err);
        }
      }
    } finally {
      this.pumping = false;
    }
  }
}
"""
    (dist_dir / "index.mjs").write_text(code, encoding="utf-8")
    return tmp_path


def test_end_to_end_media_pipeline_verified(tmp_path: Path) -> None:
    adapter = _load_adapter()
    pv_dir = _install_peervault_esm(tmp_path)
    result = adapter.build_verified_media_surface(FIXTURE_PATH, peervault_dir=pv_dir)
    assert result["verification"]["passed"] is True
    assert result["verification"]["score"] == 100
    surface = result["surface"]
    assert surface["component_type"] == "card"
    assert surface["status"] in ("ready", "degraded")
    props = surface["props"]
    assert props["rows_in"] == 20
    assert props["rows_in"] == props["rows_out"] + props["rows_rejected"]
    assert props["bounded_peak_buffered_bytes"] <= 16384
    assert props["bounded_peak_buffered_bytes"] < props["baseline_peak_buffered_bytes"]


def test_overload_eviction_preserves_keyframes_and_conservation(tmp_path: Path) -> None:
    adapter = _load_adapter()
    pv_dir = _install_peervault_esm(tmp_path)
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    fixture["options"]["maxBufferedBytes"] = 8192
    fixture["options"]["highWaterBytes"] = 6144
    fixture["options"]["lowWaterBytes"] = 2048
    fixture["options"]["overloadPolicy"] = "drop-oldest-non-keyframe"
    fixture["options"]["sinkDelayMs"] = 3.0
    p = tmp_path / "evict.json"
    p.write_text(json.dumps(fixture), encoding="utf-8")

    result = adapter.build_verified_media_surface(p, peervault_dir=pv_dir)
    props = result["surface"]["props"]
    assert props["rows_in"] == 20
    assert props["rows_in"] == props["rows_out"] + props["rows_rejected"]
    assert props["dropped_backpressure"] > 0
    assert props["keyframe_delivered"] >= 1


def test_reject_mode_counts_rejected_chunks(tmp_path: Path) -> None:
    adapter = _load_adapter()
    pv_dir = _install_peervault_esm(tmp_path)
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    fixture["options"]["maxBufferedBytes"] = 6144
    fixture["options"]["highWaterBytes"] = 4096
    fixture["options"]["lowWaterBytes"] = 2048
    fixture["options"]["overloadPolicy"] = "reject"
    fixture["options"]["sinkDelayMs"] = 2.0
    p = tmp_path / "reject.json"
    p.write_text(json.dumps(fixture), encoding="utf-8")

    result = adapter.build_verified_media_surface(p, peervault_dir=pv_dir)
    props = result["surface"]["props"]
    assert props["rows_in"] == 20
    assert props["rejected_backpressure"] > 0
    assert props["rows_in"] == props["delivered"] + props["dropped_backpressure"] + props["rejected_backpressure"] + props["timed_out"]


def test_idempotent_replay_produces_identical_conservation(tmp_path: Path) -> None:
    adapter = _load_adapter()
    pv_dir = _install_peervault_esm(tmp_path)
    first = adapter.build_verified_media_surface(FIXTURE_PATH, peervault_dir=pv_dir)
    second = adapter.build_verified_media_surface(FIXTURE_PATH, peervault_dir=pv_dir)
    for key in ("rows_in", "rows_out", "rows_rejected", "baseline_peak_buffered_bytes"):
        assert first["surface"]["props"][key] == second["surface"]["props"][key]
    assert first["verification"]["score"] == 100
    assert second["verification"]["score"] == 100


def test_invalid_fixture_and_missing_entry_rejected(tmp_path: Path) -> None:
    adapter = _load_adapter()
    pv_dir = _install_peervault_esm(tmp_path)
    bad = tmp_path / "empty.json"
    bad.write_text(json.dumps({"chunks": [], "options": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty 'chunks'"):
        adapter.build_verified_media_surface(bad, peervault_dir=pv_dir)

    missing = tmp_path / "missing_peervault"
    with pytest.raises(adapter.PeerVaultAdapterError, match="does not exist"):
        adapter.build_verified_media_surface(FIXTURE_PATH, peervault_dir=missing)


def test_malformed_node_stdout_raises_adapter_error(tmp_path: Path) -> None:
    adapter = _load_adapter()
    broken_dir = _install_peervault_esm(tmp_path, broken_mode="malformed_stdout")
    with pytest.raises(adapter.PeerVaultAdapterError, match="Malformed JSON"):
        adapter.build_verified_media_surface(FIXTURE_PATH, peervault_dir=broken_dir)


def test_cli_run_example_exits_zero(tmp_path: Path) -> None:
    pv_dir = _install_peervault_esm(tmp_path)
    proc = subprocess.run(
        [
            sys.executable,
            str(INTEGRATION_DIR / "run_example.py"),
            "--fixture",
            str(FIXTURE_PATH),
            "--peervault-dir",
            str(pv_dir),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["verification"]["passed"] is True
    assert parsed["surface"]["props"]["rows_in"] == 20
    assert parsed["surface"]["props"]["rows_in"] == parsed["surface"]["props"]["rows_out"] + parsed["surface"]["props"]["rows_rejected"]
