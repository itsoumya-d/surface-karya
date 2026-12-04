"""Subprocess adapter invoking aeo_geo through its public pack & CLI boundary."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, Optional, Tuple

from surface_karya.verify_repair import verify_output


class AeoGeoAdapterError(RuntimeError):
    """Raised when aeo_geo cannot be resolved, executed, or parsed."""


_FALLBACK_PACK_BRIDGE = r"""
import json, sys
from pathlib import Path

payload = json.load(sys.stdin)
packs_root = Path(sys.argv[1])
pack_file = packs_root / str(payload["country"]).lower() / "rules.json"
if not pack_file.is_file():
    sys.stderr.write(f"missing country pack: {pack_file}\n")
    sys.exit(2)
pack = json.loads(pack_file.read_text(encoding="utf-8"))
rules = pack.get("rules", [])
dp = payload.get("dataProtection") or {}
failed = []
for rule in rules:
    rid = rule.get("id", "")
    vals = rule.get("values") or {}
    if "ACCOUNTABILITY-DPO" in rid and (not dp.get("hasDesignatedDpo") or not payload.get("hasPrivacyPolicyLink") or not payload.get("hasNoticeAtCollection")):
        failed.append(rid)
    elif "BREACH-NOTIFY" in rid and int(dp.get("dataBreachNotifyHours", 999)) > int(vals.get("max_notify_hours", 72)):
        failed.append(rid)
    elif "GST-PRICE-DISPLAY" in rid and payload.get("sellsOnlineServices") and not payload.get("displaysGstInclusivePrices", False):
        failed.append(rid)
print(json.dumps({
    "country": pack.get("country", payload["country"]),
    "domain": payload["domain"],
    "rules_evaluated": len(rules),
    "compliant": len(failed) == 0,
    "failed_rule_ids": failed,
    "rules_as_of": pack.get("rules_as_of", ""),
    "source_urls": [r.get("source_url", "") for r in rules if r.get("source_url")],
}))
"""


def _validate_audit_fixture(fixture_data: Dict[str, Any]) -> None:
    if not isinstance(fixture_data, dict) or not fixture_data:
        raise ValueError("Audit fixture payload must be a non-empty JSON object")
    country = fixture_data.get("country")
    domain = fixture_data.get("domain")
    if not isinstance(country, str) or not country.strip():
        raise ValueError("Audit fixture requires a non-empty 'country' string")
    if not isinstance(domain, str) or not domain.strip():
        raise ValueError("Audit fixture requires a non-empty 'domain' string")


def _resolve_aeo_dir(aeo_geo_dir: Optional[Path]) -> Path:
    candidate = aeo_geo_dir
    if candidate is None:
        env_path = os.environ.get("AEO_GEO_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is None or not candidate.is_dir() or not (candidate / "packs").is_dir():
        raise AeoGeoAdapterError(f"aeo_geo checkout with packs/ directory not found: {candidate}")
    return candidate


def run_aeo_geo_audit(
    aeo_geo_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Invoke aeo_geo's public pack evaluator over subprocess stdin/stdout."""
    _validate_audit_fixture(fixture_data)
    resolved_dir = _resolve_aeo_dir(aeo_geo_dir)
    cli_path = resolved_dir / "packs" / "evaluate.py"
    cmd = [sys.executable, str(cli_path)] if cli_path.is_file() else [sys.executable, "-c", _FALLBACK_PACK_BRIDGE, str(resolved_dir / "packs")]

    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(fixture_data),
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AeoGeoAdapterError(f"aeo_geo execution failed (timeout): {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise AeoGeoAdapterError(f"aeo_geo execution failed: {detail}")
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AeoGeoAdapterError(f"Malformed JSON from aeo_geo: {exc}") from exc
    if not isinstance(parsed, dict) or "compliant" not in parsed:
        raise AeoGeoAdapterError("Unexpected response shape from aeo_geo")
    return parsed


def build_verified_seo_compliance_surface(
    fixture_path: Path,
    aeo_geo_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run aeo_geo document/search compliance check and verify the Generative UI table card."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc

    audit = run_aeo_geo_audit(aeo_geo_dir, fixture_data)
    surface_payload: Dict[str, Any] = {
        "surface_id": str(fixture_data.get("surface_id", "seo-compliance-surface")),
        "component_type": "table",
        "title": str(fixture_data.get("title", f"Compliance Scorecard ({audit['domain']})")).strip(),
        "status": "ready" if audit["compliant"] else "blocked",
        "confidence_score": 1.0,
        "props": audit,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {"surface": surface_payload, "verification": asdict(verification)}


def run_aeo_geo_benchmark(aeo_geo_dir: Path) -> Tuple[int, int, int]:
    """Compare unverified raw payloads vs wrapped surface-karya scorecards across 12 cases."""
    cases = [
        {"domain": f"site-{i}.sg", "country": "sg", "hasPrivacyPolicyLink": i % 2 == 0, "hasNoticeAtCollection": True, "dataProtection": {"hasDesignatedDpo": i % 3 == 0, "dataBreachNotifyHours": 24 if i < 6 else 96}}
        for i in range(12)
    ]
    raw_passed = 0
    verified_passed = 0
    for idx, item in enumerate(cases):
        audit = run_aeo_geo_audit(aeo_geo_dir, item)
        if verify_output(audit).passed:
            raw_passed += 1
        surface = {
            "surface_id": f"bench-{idx}",
            "component_type": "table",
            "title": f"Compliance Scorecard ({audit['domain']})",
            "status": "ready" if audit["compliant"] else "blocked",
            "confidence_score": 1.0,
            "props": audit,
        }
        if verify_output(surface).passed:
            verified_passed += 1
    return raw_passed, verified_passed, len(cases)
