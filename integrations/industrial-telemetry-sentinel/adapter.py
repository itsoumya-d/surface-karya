"""Subprocess bridge connecting surface-karya to industrial-telemetry-sentinel public CLI."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Dict, Optional

from surface_karya.verify_repair import verify_output


class TelemetrySentinelAdapterError(RuntimeError):
    """Raised when industrial-telemetry-sentinel cannot be resolved, run, or parsed."""


def _resolve_sentinel_dir(sentinel_dir: Optional[Path]) -> Optional[Path]:
    candidate = Path(sentinel_dir) if sentinel_dir is not None else None
    if candidate is None:
        env_val = os.environ.get("INDUSTRIAL_TELEMETRY_SENTINEL_DIR", "").strip()
        if env_val:
            candidate = Path(env_val)
    if candidate is not None and not candidate.is_dir():
        raise TelemetrySentinelAdapterError(f"industrial-telemetry-sentinel directory does not exist: {candidate}")
    return candidate


def _validate_fixture(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Fixture payload must be a JSON object")
    env = data.get("envelope")
    readings = data.get("readings")
    if not isinstance(env, dict) or not str(env.get("tag_id") or "").strip():
        raise ValueError("Fixture payload requires non-empty 'envelope' with 'tag_id'")
    if not isinstance(readings, list) or not readings:
        raise ValueError("Fixture payload requires a non-empty 'readings' list")
    return data


def run_telemetry_optimize(
    sentinel_dir: Optional[Path],
    fixture_path: Path,
    *,
    horizon_steps: int = 3,
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Invoke telemetry_sentinel.cli optimize via subprocess on fixture_path."""
    if isinstance(horizon_steps, bool) or not isinstance(horizon_steps, int) or horizon_steps <= 0:
        raise ValueError("horizon_steps must be a positive integer")
    resolved = _resolve_sentinel_dir(sentinel_dir)
    env = dict(os.environ)
    if resolved is not None:
        src_dir = resolved / "src"
        extra = str(src_dir if src_dir.is_dir() else resolved)
        prev = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{extra}{os.pathsep}{prev}" if prev else extra

    cmd = [
        sys.executable,
        "-m",
        "telemetry_sentinel.cli",
        "optimize",
        "--input",
        str(fixture_path),
        "--horizon-steps",
        str(horizon_steps),
    ]
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, env=env, timeout=timeout_seconds, check=False)
    except subprocess.TimeoutExpired as exc:
        raise TelemetrySentinelAdapterError(f"industrial-telemetry-sentinel timed out after {timeout_seconds}s") from exc
    except OSError as exc:
        raise TelemetrySentinelAdapterError(f"Failed to launch industrial-telemetry-sentinel CLI: {exc}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise TelemetrySentinelAdapterError(f"telemetry_sentinel.cli exited {proc.returncode}: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise TelemetrySentinelAdapterError(f"Malformed JSON from telemetry_sentinel.cli: {exc}") from exc

    if not isinstance(parsed, dict) or "rows_in" not in parsed or "rows_out" not in parsed:
        raise TelemetrySentinelAdapterError("Unexpected JSON shape from telemetry_sentinel.cli optimize")
    return parsed


def build_verified_telemetry_surface(
    fixture_path: Path,
    sentinel_dir: Optional[Path] = None,
    *,
    horizon_steps: int = 3,
    runner: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run telemetry optimization + rejection accounting and verify the Generative UI card."""
    if isinstance(horizon_steps, bool) or not isinstance(horizon_steps, int) or horizon_steps <= 0:
        raise ValueError("horizon_steps must be a positive integer")
    try:
        raw = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load fixture {fixture_path}: {exc}") from exc
    _validate_fixture(raw)

    invoke = runner if runner is not None else run_telemetry_optimize
    out = invoke(sentinel_dir, Path(fixture_path), horizon_steps=horizon_steps)

    rows_in = int(out["rows_in"])
    rows_out = int(out["rows_out"])
    rows_rejected = int(out.get("rows_rejected", rows_in - rows_out))
    if rows_in != rows_out + rows_rejected:
        raise TelemetrySentinelAdapterError(f"Row conservation violated: {rows_in} != {rows_out} + {rows_rejected}")

    recs = list(out.get("recommendations", []))
    surface = {
        "surface_id": "telemetry_ops_card",
        "component_type": "card",
        "title": "Telemetry Feed & Setpoint Gate",
        "status": "ready" if rows_rejected == 0 else "warning",
        "confidence_score": 1.0,
        "props": {
            "rows_in": rows_in,
            "rows_out": rows_out,
            "rows_rejected": rows_rejected,
            "recommendation_count": len(recs),
        },
    }
    verification = verify_output(surface)
    return {
        "integration": "industrial-telemetry-sentinel",
        "rows_in": rows_in,
        "rows_out": rows_out,
        "rows_rejected": rows_rejected,
        "elapsed_ms": float(out.get("elapsed_ms", 0.0)),
        "recommendations": recs,
        "surface": surface,
        "verification": {"score": verification.score, "passed": verification.passed, "checks": [asdict(c) for c in verification.checks]},
    }
