"""HTTP adapter connecting surface-karya to factory-monitor's public REST API.

Calls factory-monitor strictly through its published HTTP endpoints:
- POST /api/v1/audit/corrections
- POST /api/v1/audit/corrections/{correction_id}/commit
Never copies factory-monitor Rust code.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from surface_karya.verify_repair import verify_output

BIG_DELTA_CONFIRM = 100
REQUIRED_STRING_KEYS = ("zone_id", "ts_from", "ts_to", "operator_id")


class FactoryMonitorAdapterError(RuntimeError):
    """Raised when factory-monitor REST calls fail or return malformed JSON."""


def validate_correction_payload(case: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and project a case into factory-monitor's CorrectionSubmit JSON."""
    if not isinstance(case, dict):
        raise ValueError("case must be a JSON object")
    for key in REQUIRED_STRING_KEYS:
        val = case.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"missing or empty required field '{key}'")

    reported = case.get("reported_count")
    actual = case.get("actual_count")
    if isinstance(reported, bool) or not isinstance(reported, int) or reported < 0:
        raise ValueError("reported_count must be a non-negative integer")
    if isinstance(actual, bool) or not isinstance(actual, int) or actual < 0:
        raise ValueError("actual_count must be a non-negative integer")

    failure_tags = case.get("failure_tags", 0)
    if isinstance(failure_tags, bool) or not isinstance(failure_tags, int) or failure_tags < 0:
        raise ValueError("failure_tags must be a non-negative integer bitmask")

    notes = case.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise ValueError("notes must be a string or null")

    return {
        "zone_id": case["zone_id"].strip(),
        "reported_count": reported,
        "actual_count": actual,
        "ts_from": case["ts_from"].strip(),
        "ts_to": case["ts_to"].strip(),
        "failure_tags": failure_tags,
        "notes": notes,
        "operator_id": case["operator_id"].strip(),
        "wants_retrain": bool(case.get("wants_retrain", False)),
    }


def post_json(
    url: str,
    payload: Dict[str, Any],
    api_key: Optional[str] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Send an HTTP POST JSON request and return the parsed JSON object."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["x-api-key"] = api_key
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:200]
        raise FactoryMonitorAdapterError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except Exception as exc:
        raise FactoryMonitorAdapterError(f"request failed for {url}: {type(exc).__name__}: {exc}") from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FactoryMonitorAdapterError(f"invalid JSON from {url}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise FactoryMonitorAdapterError(f"expected JSON object from {url}")
    return parsed


def submit_corrections(
    base_url: str,
    cases: List[Dict[str, Any]],
    api_key: Optional[str] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Submit audit corrections via factory-monitor REST API with big-delta gating."""
    if not isinstance(cases, list):
        raise ValueError("cases must be a list")
    root = base_url.rstrip("/")
    results: List[Dict[str, Any]] = []
    committed = 0
    awaiting = 0
    rejected = 0

    for case in cases:
        case_id = str(case.get("case_id", "unknown")) if isinstance(case, dict) else "unknown"
        try:
            payload = validate_correction_payload(case)
        except ValueError as exc:
            rejected += 1
            results.append({"case_id": case_id, "action": "rejected", "reason": str(exc)})
            continue

        created = post_json(f"{root}/api/v1/audit/corrections", payload, api_key=api_key, timeout=timeout)
        correction_id = created.get("correction_id")
        reward = created.get("reward_computed")
        if not isinstance(correction_id, str) or not correction_id:
            raise FactoryMonitorAdapterError("missing correction_id in /api/v1/audit/corrections response")
        if isinstance(reward, bool) or not isinstance(reward, (int, float)):
            raise FactoryMonitorAdapterError("missing numeric reward_computed in response")

        delta = abs(payload["actual_count"] - payload["reported_count"])
        needs_confirm = delta > BIG_DELTA_CONFIRM
        confirm_flag = bool(case.get("confirm_big_delta", False))
        if needs_confirm and not confirm_flag:
            awaiting += 1
            results.append(
                {
                    "case_id": case_id,
                    "correction_id": correction_id,
                    "action": "awaiting_confirmation",
                    "delta": delta,
                    "reward_computed": float(reward),
                }
            )
            continue

        post_json(
            f"{root}/api/v1/audit/corrections/{correction_id}/commit",
            {"confirm": confirm_flag or None},
            api_key=api_key,
            timeout=timeout,
        )
        committed += 1
        results.append(
            {
                "case_id": case_id,
                "correction_id": correction_id,
                "action": "committed",
                "delta": delta,
                "reward_computed": float(reward),
            }
        )

    total = len(cases)
    return {
        "total_count": total,
        "committed_count": committed,
        "awaiting_confirmation_count": awaiting,
        "rejected_count": rejected,
        "conservation_ok": committed + awaiting + rejected == total,
        "results": results,
    }


def build_verified_audit_surface(
    fixture_path: Path,
    base_url: str,
    api_key: Optional[str] = None,
    timeout: float = 5.0,
) -> Dict[str, Any]:
    """Run fixture corrections against factory-monitor and verify a summary UI card."""
    data = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError("fixture must be a JSON object with a 'cases' list")

    summary = submit_corrections(base_url, data["cases"], api_key=api_key, timeout=timeout)
    surface = {
        "surface_id": "factory-monitor-audit-summary",
        "component_type": "card",
        "title": "Audit Correction Batch Summary",
        "status": "approved" if summary["awaiting_confirmation_count"] == 0 else "pending_review",
        "confidence_score": 1.0 if summary["conservation_ok"] else 0.0,
        "props": {
            "total_count": summary["total_count"],
            "committed_count": summary["committed_count"],
            "awaiting_confirmation_count": summary["awaiting_confirmation_count"],
            "rejected_count": summary["rejected_count"],
            "conservation_ok": summary["conservation_ok"],
        },
    }
    score = verify_output(surface)
    return {
        **summary,
        "surface": surface,
        "verification": {"score": score.score, "threshold": score.threshold, "passed": score.passed},
    }
