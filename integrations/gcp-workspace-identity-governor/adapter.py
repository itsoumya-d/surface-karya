"""Subprocess bridge connecting surface-karya to gcp-workspace-identity-governor public API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from surface_karya.verify_repair import verify_output


class GcpGovernorAdapterError(RuntimeError):
    """Raised when gcp-workspace-identity-governor cannot be resolved, executed, or parsed."""


_BRIDGE_SCRIPT = r"""
import json, sys
from governor import JurisdictionGovernor

payload = json.loads(sys.stdin.read())
gov = JurisdictionGovernor(country=payload["country"])
res = gov.audit_logging_policy(
    retention_days=payload["retention_days"],
    reporting_hours=payload.get("reporting_hours"),
)
print(json.dumps({
    "country": gov.country,
    "compliant": bool(res.get("compliant")),
    "action": str(res.get("action", "")),
    "details": res,
}))
"""


def resolve_governor_dir(governor_dir: Optional[Path | str] = None) -> Path:
    """Resolve the gcp-workspace-identity-governor repository root."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    candidates = []
    if governor_dir is not None:
        candidates.append(Path(governor_dir))
    else:
        env_val = os.environ.get("GOVERNOR_DIR")
        if env_val:
            candidates.append(Path(env_val))
        candidates.extend(
            [
                repo_root.parent / "gcp-workspace-identity-governor",
                repo_root.parent / "ref" / "gcp-workspace-identity-governor",
                repo_root.parent.parent / "gcp-workspace-identity-governor",
            ]
        )

    for cand in candidates:
        if (cand / "src" / "governor" / "country_pack.py").is_file():
            return cand.resolve()

    raise GcpGovernorAdapterError(
        "Could not find gcp-workspace-identity-governor (expected src/governor/country_pack.py). "
        "Clone it and pass --governor-dir <path> or set GOVERNOR_DIR=<path>."
    )


def _require_int(data: Dict[str, Any], key: str, *, allow_none: bool = False) -> Optional[int]:
    if key not in data or data[key] is None:
        if allow_none:
            return None
        raise GcpGovernorAdapterError(f"governance_input missing required integer '{key}'")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise GcpGovernorAdapterError(
            f"governance_input field '{key}' must be a non-negative integer, got {value!r}"
        )
    return value


def run_governor_logging_audit(
    country: str,
    retention_days: int,
    reporting_hours: Optional[int] = None,
    *,
    governor_dir: Path,
) -> Dict[str, Any]:
    """Invoke JurisdictionGovernor.audit_logging_policy via subprocess."""
    if not isinstance(country, str) or not country.strip():
        raise GcpGovernorAdapterError("country must be a non-empty string")
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or retention_days < 0:
        raise GcpGovernorAdapterError("retention_days must be a non-negative integer")
    if reporting_hours is not None and (
        isinstance(reporting_hours, bool) or not isinstance(reporting_hours, int) or reporting_hours < 0
    ):
        raise GcpGovernorAdapterError("reporting_hours must be a non-negative integer or None")

    env = os.environ.copy()
    src_dir = str((governor_dir / "src").resolve())
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir

    proc = subprocess.run(
        [sys.executable, "-c", _BRIDGE_SCRIPT],
        input=json.dumps(
            {
                "country": country,
                "retention_days": retention_days,
                "reporting_hours": reporting_hours,
            }
        ),
        cwd=str(governor_dir),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    if proc.returncode != 0:
        raise GcpGovernorAdapterError(
            f"gcp-workspace-identity-governor failed (rc={proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()[:240]}"
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GcpGovernorAdapterError(
            f"gcp-workspace-identity-governor returned non-JSON output: {proc.stdout.strip()[:160]}"
        ) from exc

    if not isinstance(payload, dict) or "compliant" not in payload:
        raise GcpGovernorAdapterError("governor response missing 'compliant' field")
    return payload


def evaluate_combined_surface(
    case: Dict[str, Any],
    *,
    governor_dir: Path,
) -> Dict[str, Any]:
    """Gate an agent UI surface on both verify_output and JurisdictionGovernor."""
    if not isinstance(case, dict) or not case:
        raise GcpGovernorAdapterError("case must be a non-empty JSON object")

    case_id = str(case.get("case_id") or "")
    if not case_id:
        raise GcpGovernorAdapterError("case missing required 'case_id'")

    country = case.get("country")
    if not isinstance(country, str) or not country.strip():
        raise GcpGovernorAdapterError(f"case '{case_id}' missing string 'country'")

    envelope = case.get("surface_envelope")
    if not isinstance(envelope, dict) or not envelope:
        raise GcpGovernorAdapterError(f"case '{case_id}' missing non-empty 'surface_envelope'")

    gov_in = case.get("governance_input")
    if not isinstance(gov_in, dict):
        raise GcpGovernorAdapterError(f"case '{case_id}' missing object 'governance_input'")

    retention_days = _require_int(gov_in, "retention_days")
    assert retention_days is not None
    reporting_hours = _require_int(gov_in, "reporting_hours", allow_none=True)

    ui_result = verify_output(envelope)
    gov_result = run_governor_logging_audit(
        country,
        retention_days,
        reporting_hours,
        governor_dir=governor_dir,
    )

    combined_passed = bool(ui_result.passed and gov_result["compliant"])
    return {
        "case_id": case_id,
        "country": gov_result["country"],
        "ui_passed": bool(ui_result.passed),
        "ui_score": int(ui_result.score),
        "gov_compliant": bool(gov_result["compliant"]),
        "gov_action": str(gov_result.get("action", "")),
        "combined_passed": combined_passed,
        "exit_code": 0 if combined_passed else 2,
    }
