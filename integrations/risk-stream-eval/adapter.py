"""Subprocess adapter joining surface-karya UI verification with risk-stream-eval's public CLI."""
from __future__ import annotations

import json
import math
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

from surface_karya.verify_repair import verify_output


class RiskStreamBridgeError(RuntimeError):
    """Typed error raised on invalid inputs or risk-stream-eval CLI failures."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RiskStreamCardReport:
    initial_score: int
    final_score: int
    risk_passed: bool
    card_score: int
    card_passed: bool
    human_issues: Tuple[str, ...]
    elapsed_ms: float
    card: Dict[str, Any]


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[idx], 3)


def call_risk_stream_cli(
    risk_stream_dir: Path,
    fixture_path: Path,
    command: str = "repair",
    timeout_s: float = 15.0,
) -> Dict[str, Any]:
    """Invoke risk-stream-eval's public scripts/skill_cli.mjs via Node subprocess."""
    cli = risk_stream_dir / "scripts" / "skill_cli.mjs"
    if not cli.is_file():
        raise RiskStreamBridgeError("CLI_MISSING", f"Missing risk-stream-eval CLI at {cli}")
    if not fixture_path.is_file():
        raise RiskStreamBridgeError("FIXTURE_MISSING", f"Missing fixture at {fixture_path}")
    if command not in {"inspect", "repair"}:
        raise RiskStreamBridgeError("INVALID_COMMAND", f"Unsupported command: {command}")
    try:
        proc = subprocess.run(
            ["node", str(cli), command, "--fixture", str(fixture_path)],
            cwd=str(risk_stream_dir),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise RiskStreamBridgeError("CLI_FAILED", f"Failed executing risk-stream-eval CLI: {exc}") from exc
    if proc.returncode != 0:
        raise RiskStreamBridgeError("CLI_NONZERO", f"risk-stream-eval exited {proc.returncode}: {proc.stderr.strip()}")
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RiskStreamBridgeError("MALFORMED_OUTPUT", "risk-stream-eval returned invalid JSON") from exc
    if not isinstance(parsed, dict):
        raise RiskStreamBridgeError("MALFORMED_OUTPUT", "Expected JSON object from risk-stream-eval")
    return parsed


def build_verified_risk_card(
    payload: Dict[str, Any],
    runner: Callable[[], Dict[str, Any]] | None = None,
) -> RiskStreamCardReport:
    """Wrap risk-stream-eval dry-run output into a rubric-verified surface-karya UI card."""
    t0 = time.perf_counter()
    data = runner() if runner is not None else payload
    if not isinstance(data, dict) or "finalScore" not in data or "passed" not in data:
        raise RiskStreamBridgeError("MALFORMED_OUTPUT", "Missing finalScore/passed keys in risk-stream-eval output")
    init_score = int(data.get("initialScore", data["finalScore"]))
    final_score = int(data["finalScore"])
    risk_passed = bool(data["passed"])
    issues = tuple(str(x) for x in (data.get("humanIssues") or ()))
    card: Dict[str, Any] = {
        "surface_id": "risk_stream_eval_card",
        "component_type": "card",
        "title": "Risk Stream Evaluation Summary",
        "status": "READY" if risk_passed else "NEEDS_REVIEW",
        "confidence_score": max(0.0, min(1.0, final_score / 100.0)),
        "props": {
            "initial_score": init_score,
            "final_score": final_score,
            "human_issue_count": len(issues),
        },
    }
    verdict = verify_output(card)
    return RiskStreamCardReport(
        initial_score=init_score,
        final_score=final_score,
        risk_passed=risk_passed,
        card_score=verdict.score,
        card_passed=verdict.passed,
        human_issues=issues,
        elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        card=card,
    )


def benchmark_card_pipeline(fixture_output: Dict[str, Any], iterations: int = 20) -> Dict[str, Any]:
    """Measure p95 latency in milliseconds for wrapping and verifying risk-stream-eval cards."""
    latencies: list[float] = []
    passed = 0
    for _ in range(iterations):
        rep = build_verified_risk_card(fixture_output)
        latencies.append(rep.elapsed_ms)
        if rep.card_passed:
            passed += 1
    return {"iterations": iterations, "cards_verified": passed, "p95_ms": _p95(latencies)}
