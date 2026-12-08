"""Subprocess bridge connecting surface-karya to database-operations-sentinel public API."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional

from surface_karya.verify_repair import verify_output


class DatabaseSentinelAdapterError(RuntimeError):
    """Raised when database-operations-sentinel cannot be resolved, run, or parsed."""


_BRIDGE_SCRIPT = r"""
import json, sys
from sentinel import (
    DatabaseEngineType,
    FailoverEvaluator,
    FailoverPolicy,
    FailoverRecommendation,
    NodeRole,
    NodeTelemetry,
    SyncState,
    evaluate_country_compliance,
)

payload = json.load(sys.stdin)
results = []
for row in payload["cases"]:
    report = evaluate_country_compliance(row["country"], row["state"])
    evaluator = FailoverEvaluator(FailoverPolicy())
    standby = NodeTelemetry(
        node_id=f"{row['clusterId']}-standby",
        engine=DatabaseEngineType.POSTGRESQL,
        role=NodeRole.STANDBY,
        is_alive=True,
        sync_state=SyncState.SYNCHRONIZED,
        replication_lag_seconds=float(row.get("lagSeconds", 0.0)),
    )
    ha = evaluator.evaluate_cluster(row["clusterId"], DatabaseEngineType.POSTGRESQL, None, [standby])
    ha_safe = ha.recommendation in (
        FailoverRecommendation.PROMOTE_REPLICA,
        FailoverRecommendation.NONE_STEADY_STATE,
    )
    compliant = bool(report.passed and ha_safe)
    results.append({
        "caseId": row["caseId"],
        "country": report.country,
        "compliant": compliant,
        "controlsPassed": int(report.controls_passed),
        "controlsTotal": int(report.controls_total),
        "failoverAction": ha.recommendation.value,
        "expectedCompliant": bool(row.get("expectedCompliant", True)),
    })

print(json.dumps({"results": results}))
"""


def _validate_cases(data: Dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("Fixture payload must be a JSON object")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Fixture payload requires a non-empty 'cases' list")
    for idx, row in enumerate(cases):
        if not isinstance(row, dict) or not str(row.get("caseId") or "").strip():
            raise ValueError(f"cases[{idx}] requires a non-empty 'caseId'")
        if not isinstance(row.get("state"), dict) or not str(row.get("country") or "").strip():
            raise ValueError(f"cases[{idx}] requires 'country' and 'state' object")


def _resolve_sentinel_dir(sentinel_dir: Optional[Path]) -> Optional[Path]:
    candidate = sentinel_dir
    if candidate is None:
        env_val = os.environ.get("DATABASE_OPERATIONS_SENTINEL_DIR", "").strip()
        if env_val:
            candidate = Path(env_val)
    if candidate is not None and not candidate.is_dir():
        raise DatabaseSentinelAdapterError(f"database-operations-sentinel directory does not exist: {candidate}")
    return candidate


def run_sentinel_governance_check(
    sentinel_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Invoke database-operations-sentinel public API via subprocess over JSON stdin/stdout."""
    _validate_cases(fixture_data)
    resolved = _resolve_sentinel_dir(sentinel_dir)
    env = dict(os.environ)
    if resolved is not None:
        prev = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{resolved}{os.pathsep}{prev}" if prev else str(resolved)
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
        raise DatabaseSentinelAdapterError(f"database-operations-sentinel timed out after {timeout_seconds}s") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise DatabaseSentinelAdapterError(f"database-operations-sentinel execution failed: {detail}")
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise DatabaseSentinelAdapterError(f"Malformed JSON from database-operations-sentinel: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("results"), list):
        raise DatabaseSentinelAdapterError("Unexpected output shape (missing 'results')")
    return parsed


def build_verified_governance_surface(
    fixture_path: Path,
    sentinel_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Evaluate compliance and failover fixtures and wrap the summary in a verified UI card."""
    try:
        data = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Unable to load fixture {fixture_path}: {exc}") from exc
    out = run_sentinel_governance_check(sentinel_dir, data)
    results: List[Dict[str, Any]] = out["results"]
    compliant_count = sum(1 for r in results if r["compliant"])
    blocked_count = len(results) - compliant_count
    matched = sum(1 for r in results if r["compliant"] == r["expectedCompliant"])
    surface = {
        "surface_id": "db_governance_gate",
        "component_type": "card",
        "title": "Database Governance & Failover Status",
        "status": "ready" if blocked_count == 0 else "warning",
        "confidence_score": 1.0,
        "props": {
            "compliant_count": compliant_count,
            "blocked_count": blocked_count,
            "matched_expected": matched,
            "total_count": len(results),
        },
    }
    verification = verify_output(surface)
    return {
        "integration": "database-operations-sentinel",
        "total_count": len(results),
        "compliant_count": compliant_count,
        "blocked_count": blocked_count,
        "matched_expected": matched,
        "surface": surface,
        "verification": {"score": verification.score, "passed": verification.passed, "checks": [asdict(c) for c in verification.checks]},
    }
