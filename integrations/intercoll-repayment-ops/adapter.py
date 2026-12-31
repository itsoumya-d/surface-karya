"""Adapter connecting surface-karya UI verification to intercoll-repayment-ops public rule packs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from surface_karya.verify_repair import verify_output


class IntercollAdapterError(RuntimeError):
    """Raised when intercoll-repayment-ops rule packs cannot be resolved or parsed."""


def resolve_ops_dir(ops_dir: Optional[Path]) -> Path:
    candidate = ops_dir
    if candidate is None:
        env_val = os.environ.get("INTERCOLL_REPAYMENT_OPS_DIR", "").strip()
        if env_val:
            candidate = Path(env_val)
    if candidate is None or not candidate.is_dir():
        raise IntercollAdapterError(
            "intercoll-repayment-ops directory not found; pass --ops-dir or set INTERCOLL_REPAYMENT_OPS_DIR"
        )
    return candidate


def load_country_pack(ops_dir: Path, country: str) -> Dict[str, Any]:
    cc = str(country or "").strip().lower()
    if not cc or "/" in cc or "\\" in cc or ".." in cc:
        raise IntercollAdapterError(f"invalid country code: {country!r}")
    pack_path = ops_dir / "packs" / cc / "rules.json"
    if not pack_path.exists():
        raise IntercollAdapterError(f"country pack not found: {pack_path}")
    try:
        data = json.loads(pack_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise IntercollAdapterError(f"malformed JSON in {pack_path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise IntercollAdapterError(f"invalid pack schema in {pack_path}: expected object with 'rules' list")
    return data


def _find_rule_values(pack: Dict[str, Any], suffix: str) -> Optional[Dict[str, Any]]:
    for rule in pack.get("rules", []):
        if isinstance(rule, dict) and str(rule.get("id", "")).endswith(suffix):
            vals = rule.get("values")
            if isinstance(vals, dict):
                return vals
    return None


def evaluate_repayment_case(case: Dict[str, Any], pack: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(case, dict) or not str(case.get("caseId") or "").strip():
        raise ValueError("case must be an object with non-empty 'caseId'")
    account_id = str(case.get("accountId") or "").strip()
    country = str(case.get("country") or "").strip().lower()
    if not account_id:
        decision, reason = "escalate_human", "missing accountId requires human review"
    elif case.get("disputed") is True or case.get("breathingSpace") is True:
        decision, reason = "hold_compliance", "disputed or breathing-space account held for human review"
    else:
        hour_rule = _find_rule_values(pack, "call-hours")
        hour = case.get("contactHourLocal")
        if hour_rule and isinstance(hour, (int, float)):
            lo = hour_rule.get("earliestHourLocal", 0)
            hi = hour_rule.get("latestHourLocal", 24)
            if hour < lo or hour >= hi:
                decision = "block_contact_hours"
                reason = f"contact hour {hour} outside [{lo}, {hi}) local window"
            else:
                decision, reason = _check_affordability(case, pack)
        else:
            decision, reason = _check_affordability(case, pack)

    card = {
        "surface_id": f"repayment-{case['caseId']}",
        "component_type": "card",
        "status": "ok",
        "title": f"{country.upper()} Repayment Check: {decision}",
        "confidence_score": 1.0 if decision == "approve" else 0.95,
        "props": {
            "account_id": account_id or "UNASSIGNED",
            "country": country,
            "decision": decision,
            "reason": reason,
        },
    }
    verified = verify_output(card)
    return {
        "caseId": case["caseId"],
        "country": country,
        "decision": decision,
        "reason": reason,
        "expectedDecision": case.get("expectedDecision"),
        "cardScore": verified.score,
        "cardPassed": verified.passed,
    }


def _check_affordability(case: Dict[str, Any], pack: Dict[str, Any]) -> tuple[str, str]:
    cap_rule = _find_rule_values(pack, "affordability-cap") or {}
    share_key = "hardshipSurplusShare" if case.get("hardship") is True else "standardSurplusShare"
    share = float(cap_rule.get(share_key, 0.5))
    monthly_surplus = max(0.0, float(case.get("monthlyIncome", 0.0)) - float(case.get("monthlyExpense", 0.0)))
    weekly_cap = round((monthly_surplus * share) / 4.0, 2)
    proposed = float(case.get("proposedWeeklyPayment", 0.0))
    if proposed < 0:
        raise ValueError("proposedWeeklyPayment must be non-negative")
    if proposed > weekly_cap:
        return "block_affordability", f"weekly payment {proposed} exceeds cap {weekly_cap}"
    return "approve", f"weekly payment {proposed} within cap {weekly_cap}"


def run_repayment_governance_check(
    fixtures: Dict[str, Any],
    ops_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    if not isinstance(fixtures, dict):
        raise ValueError("Fixture payload must be a JSON object")
    cases = fixtures.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Fixture payload requires a non-empty 'cases' list")

    root = resolve_ops_dir(ops_dir)
    pack_cache: Dict[str, Dict[str, Any]] = {}
    results: List[Dict[str, Any]] = []
    baseline_matched = matched = 0
    counts: Dict[str, int] = {}

    for row in cases:
        cc = str((row or {}).get("country") or "").strip().lower()
        if cc not in pack_cache:
            pack_cache[cc] = load_country_pack(root, cc)
        res = evaluate_repayment_case(row, pack_cache[cc])
        counts[res["decision"]] = counts.get(res["decision"], 0) + 1
        if res["expectedDecision"] == "approve":
            baseline_matched += 1
        if res["decision"] == res["expectedDecision"]:
            matched += 1
        results.append(res)

    return {
        "total": len(results),
        "baseline_matched": baseline_matched,
        "matched": matched,
        "conservation_ok": sum(counts.values()) == len(results),
        "all_cards_verified": all(r["cardPassed"] and r["cardScore"] == 100 for r in results),
        "counts": dict(sorted(counts.items())),
        "results": results,
    }
