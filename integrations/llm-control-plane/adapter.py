"""Subprocess adapter invoking llm-control-plane via its public CLI interface."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, Optional

from surface_karya.verify_repair import verify_output


class ControlPlaneAdapterError(RuntimeError):
    """Raised when llm-control-plane CLI cannot be executed or returns malformed output."""


def _resolve_control_plane_dir(control_plane_dir: Optional[Path]) -> Optional[Path]:
    candidate = control_plane_dir
    if candidate is None:
        env_path = os.environ.get("LLM_CONTROL_PLANE_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is not None and not candidate.is_dir():
        raise ControlPlaneAdapterError(f"llm-control-plane directory does not exist: {candidate}")
    return candidate


def _invoke_cli(
    args: list[str],
    control_plane_dir: Optional[Path],
    timeout_seconds: float,
) -> tuple[int, Dict[str, Any]]:
    env = dict(os.environ)
    if control_plane_dir is not None:
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{control_plane_dir}{os.pathsep}{existing}" if existing else str(control_plane_dir)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "llm_control_plane.cli", *args],
            text=True,
            capture_output=True,
            env=env,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ControlPlaneAdapterError(
            f"llm-control-plane CLI timed out after {timeout_seconds}s for command: {' '.join(args)}"
        ) from exc

    if proc.returncode not in (0, 2):
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise ControlPlaneAdapterError(f"llm-control-plane CLI failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ControlPlaneAdapterError(f"Malformed JSON from llm-control-plane CLI: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ControlPlaneAdapterError("Unexpected non-object JSON from llm-control-plane CLI")
    return proc.returncode, parsed


def run_control_plane_gate(
    fixture_path: Path,
    control_plane_dir: Optional[Path] = None,
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Run verify (and dry-run repair on rubric failure) through llm-control-plane CLI."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    resolved_dir = _resolve_control_plane_dir(control_plane_dir)
    rc, verify_payload = _invoke_cli(["verify", str(fixture_path)], resolved_dir, timeout_seconds)
    if "score" not in verify_payload or "passed" not in verify_payload:
        raise ControlPlaneAdapterError("Unexpected verify response shape from llm-control-plane CLI")

    repair_payload: Optional[Dict[str, Any]] = None
    if rc == 2 or not verify_payload["passed"]:
        _, repair_payload = _invoke_cli(["repair", str(fixture_path)], resolved_dir, timeout_seconds)
        if "final_score" not in repair_payload or "passed" not in repair_payload:
            raise ControlPlaneAdapterError("Unexpected repair response shape from llm-control-plane CLI")

    initial_passed = bool(verify_payload["passed"])
    final_passed = initial_passed if repair_payload is None else bool(repair_payload["passed"])
    status = "ready" if initial_passed else ("needs_review" if final_passed else "blocked")
    final_score = int(verify_payload["score"] if repair_payload is None else repair_payload["final_score"])
    return {
        "status": status,
        "initial_score": int(verify_payload["score"]),
        "final_score": final_score,
        "initial_passed": initial_passed,
        "final_passed": final_passed,
        "repaired_fields": list((repair_payload or {}).get("repaired_fields", [])),
        "unresolved_issues": list((repair_payload or {}).get("unresolved_issues", [])),
        "repair_rounds": int((repair_payload or {}).get("rounds", 0)),
    }


def build_verified_governance_surface(
    fixture_path: Path,
    control_plane_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Gate a gateway JSON envelope via llm-control-plane and verify the resulting UI card."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc
    if not isinstance(fixture_data, dict) or not fixture_data:
        raise ValueError(f"Fixture JSON in {fixture_path} must be a non-empty object")

    gate_result = run_control_plane_gate(
        fixture_path,
        control_plane_dir=control_plane_dir,
        timeout_seconds=timeout_seconds,
    )
    surface_payload: Dict[str, Any] = {
        "surface_id": f"llm-gate-{fixture_data.get('trace_id', 'unknown').strip() or 'unknown'}",
        "component_type": "card",
        "title": "LLM Gateway Governance Check",
        "status": gate_result["status"],
        "confidence_score": max(0.0, min(1.0, gate_result["final_score"] / 100.0)),
        "props": gate_result,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {
        "surface": surface_payload,
        "verification": asdict(verification),
    }
