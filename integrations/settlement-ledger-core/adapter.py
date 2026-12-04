"""Subprocess adapter invoking settlement-ledger-core via its public API."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, Optional

from surface_karya.verify_repair import verify_output


class SettlementLedgerAdapterError(RuntimeError):
    """Raised when settlement-ledger-core cannot be resolved, executed, or parsed."""


_BRIDGE_SCRIPT = r"""
import json, sys
from settlement_ledger_core import AtomicBatchLedger, PostingLine

payload = json.load(sys.stdin)
ledger = AtomicBatchLedger(country=payload.get("country", "sg"))
entries = [
    (
        str(entry["entry_key"]),
        [PostingLine(str(line["account"]), int(line["delta_minor"])) for line in entry["lines"]],
    )
    for entry in payload["entries"]
]
floors = {str(k): int(v) for k, v in payload.get("account_floors", {}).items()} or None
result = ledger.commit_atomic_batch(str(payload["batch_key"]), entries, account_floors=floors)
if payload.get("replay"):
    result = ledger.commit_atomic_batch(str(payload["batch_key"]), entries, account_floors=floors)
print(json.dumps({
    "country": ledger.country,
    "batch_key": result.batch_key,
    "entry_count": result.entry_count,
    "deduplicated": result.deduplicated,
    "trial_balance_net": ledger.trial_balance_net(),
    "chain_valid": ledger.verify_chain(),
    "chain_hash": result.chain_hash,
}))
"""


def _validate_batch_payload(payload: Dict[str, Any]) -> None:
    if not isinstance(payload, dict):
        raise ValueError("Settlement batch fixture must be a JSON object")
    batch_key = payload.get("batch_key")
    if not isinstance(batch_key, str) or not batch_key.strip():
        raise ValueError("Settlement batch fixture requires a non-empty 'batch_key' string")
    entries = payload.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Settlement batch fixture requires a non-empty 'entries' list")
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict) or not {"entry_key", "lines"} <= set(entry):
            raise ValueError(f"Entry at index {idx} must define 'entry_key' and 'lines'")
        lines = entry["lines"]
        if not isinstance(lines, list) or not lines:
            raise ValueError(f"Entry at index {idx} requires non-empty 'lines'")
        for line_idx, line in enumerate(lines):
            if not isinstance(line, dict) or not {"account", "delta_minor"} <= set(line):
                raise ValueError(f"Line {line_idx} in entry {idx} requires 'account' and 'delta_minor'")
            delta = line["delta_minor"]
            if isinstance(delta, bool) or not isinstance(delta, int):
                raise ValueError(f"Line {line_idx} in entry {idx} delta_minor must be integer minor units")


def _resolve_ledger_dir(ledger_dir: Optional[Path]) -> Optional[Path]:
    candidate = ledger_dir
    if candidate is None:
        env_path = os.environ.get("SETTLEMENT_LEDGER_CORE_DIR", "").strip()
        if env_path:
            candidate = Path(env_path)
    if candidate is not None and not candidate.is_dir():
        raise SettlementLedgerAdapterError(f"Settlement ledger directory does not exist: {candidate}")
    return candidate


def run_settlement_batch(
    ledger_dir: Optional[Path],
    fixture_data: Dict[str, Any],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Execute AtomicBatchLedger.commit_atomic_batch in settlement-ledger-core over subprocess stdin/stdout."""
    _validate_batch_payload(fixture_data)
    resolved_dir = _resolve_ledger_dir(ledger_dir)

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
        raise SettlementLedgerAdapterError(f"Settlement ledger subprocess timed out after {timeout_seconds}s") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise SettlementLedgerAdapterError(f"Settlement ledger execution failed: {detail}")

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SettlementLedgerAdapterError(f"Malformed JSON from settlement ledger: {exc}") from exc
    if not isinstance(parsed, dict) or "trial_balance_net" not in parsed or "chain_valid" not in parsed:
        raise SettlementLedgerAdapterError("Unexpected response shape from settlement ledger")
    return parsed


def build_verified_settlement_surface(
    fixture_path: Path,
    ledger_dir: Optional[Path] = None,
    rubric_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Commit an atomic settlement batch and validate the rendered Generative UI table envelope."""
    if not fixture_path.is_file():
        raise FileNotFoundError(f"Fixture file not found: {fixture_path}")
    try:
        fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Malformed fixture JSON in {fixture_path}: {exc}") from exc

    ledger_result = run_settlement_batch(ledger_dir, fixture_data)
    balanced_and_valid = bool(ledger_result["chain_valid"]) and ledger_result["trial_balance_net"] == 0
    surface_payload: Dict[str, Any] = {
        "surface_id": str(fixture_data.get("surface_id", "settlement-ledger-surface")),
        "component_type": "table",
        "title": str(fixture_data.get("title", "Atomic Settlement Summary")).strip() or "Atomic Settlement Summary",
        "status": "verified" if balanced_and_valid else "unbalanced",
        "confidence_score": 1.0,
        "props": ledger_result,
    }
    verification = verify_output(surface_payload, rubric_path=rubric_path)
    return {
        "surface": surface_payload,
        "verification": asdict(verification),
    }
