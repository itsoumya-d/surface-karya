"""Subprocess adapter invoking k8s-runtime-admission-guard via its public API."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, Optional

from surface_karya.verify_repair import verify_output


class AdmissionGuardAdapterError(RuntimeError):
    """Raised when k8s-runtime-admission-guard cannot be resolved, executed, or parsed."""


_BRIDGE_SCRIPT = r"""
import json, sys
from admission_guard import AdmissionValidator, DlpTransferGuard

payload = json.load(sys.stdin)
country = payload.get("country", "default")
validator = AdmissionValidator(country=country)
dlp_guard = DlpTransferGuard()

review_resp = validator.handle_admission_review({"request": payload["request"]})
resp_body = review_resp.get("response", {})
spec = payload["request"]["object"]["spec"]
dlp_result = dlp_guard.validate_workload(spec)

print(json.dumps({
    "country": country,
    "uid": resp_body.get("uid", ""),
    "allowed": bool(resp_body.get("allowed", False)),
    "admission_message": str((resp_body.get("status") or {}).get("message", "")),
    "dlp_passed": bool(dlp_result.passed),
    "dlp_risk_score": int(dlp_result.risk_score),
    "dlp_violation_codes": [str(v.code) for v in dlp_result.violations],
}))
"""


def _validate_admission_fixture(fixture_data: Dict[str, Any]) -> None:
    if not isinstance(fixture_data, dict):
        raise ValueError("Fixture payload must be a JSON object")
    req = fixture_data.get("request")
    if not isinstance(req, dict):
        raise ValueError("Fixture payload requires a 'request' object")
    obj = req.get("object")
    if not isinstance(obj, dict) or not isinstance(obj.get("spec"), dict):
        raise ValueError("Fixture payload requires 'request.object.spec' object")


def _resolve_guard_dir(guard_dir: Optional[Path]) -> Optional[Path]:
    candidate = guard_dir
    if candidate is None:
        env_path = os.environ.get("K8S_ADMISSION_GUARD_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is not None and not candidate.is_dir():
        raise AdmissionGuardAdapterError(f"Admission guard directory does not exist: {candidate}")
    return candidate


def run_admission_and_dlp_check(
    guard_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Invoke AdmissionValidator and DlpTransferGuard in k8s-runtime-admission-guard via stdin/stdout."""
    _validate_admission_fixture(fixture_data)
    resolved_dir = _resolve_guard_dir(guard_dir)

    env = dict(os.environ)
    if resolved_dir is not None:
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{resolved_dir}{os.pathsep}{existing_py}" if existing_py else str(resolved_dir)

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _BRIDGE_SCRIPT],
            input=json.dumps(fixture_data),
            text=True,
            capture_output=True,
            env=env,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AdmissionGuardAdapterError(f"Admission guard execution timed out after {timeout_seconds}s") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise AdmissionGuardAdapterError(f"Admission guard execution failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AdmissionGuardAdapterError(f"Malformed JSON from admission guard: {exc}") from exc

    if not isinstance(parsed, dict) or "allowed" not in parsed or "dlp_passed" not in parsed:
        raise AdmissionGuardAdapterError("Unexpected response shape from admission guard")
    return parsed


def build_verified_deployment_surface(
    fixture_path: Path,
    guard_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run Pod Security + DLP admission gating and verify the rendered Generative UI card."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc

    check_result = run_admission_and_dlp_check(guard_dir, fixture_data)
    permitted = bool(check_result["allowed"] and check_result["dlp_passed"])
    surface_payload: Dict[str, Any] = {
        "surface_id": str(fixture_data.get("surface_id", "k8s-admission-surface")),
        "component_type": "card",
        "title": str(fixture_data.get("title", "Kubernetes Admission Check")).strip() or "Kubernetes Admission Check",
        "status": "ready" if permitted else "blocked",
        "confidence_score": 1.0,
        "props": check_result,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {
        "surface": surface_payload,
        "verification": asdict(verification),
    }
