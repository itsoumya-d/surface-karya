"""End-to-end runnable example combining surface-karya with risk-stream-eval."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from adapter import benchmark_card_pipeline, build_verified_risk_card, call_risk_stream_cli  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify risk-stream-eval dry-run output as a surface-karya card.")
    parser.add_argument("--risk-stream-dir", default="", help="Optional path to local risk-stream-eval checkout.")
    parser.add_argument("--iterations", type=int, default=20, help="Iterations for p95 latency measurement.")
    args = parser.parse_args()

    fixture_dir = Path(__file__).parent / "fixtures"
    if args.risk_stream_dir:
        rs_dir = Path(args.risk_stream_dir)
        raw = call_risk_stream_cli(rs_dir, rs_dir / "skills" / "risk-stream-eval" / "fixtures" / "sample_report.json")
    else:
        raw = json.loads((fixture_dir / "dry_run_repair_output.json").read_text(encoding="utf-8"))

    report = build_verified_risk_card(raw)
    bench = benchmark_card_pipeline(raw, iterations=args.iterations)
    print(json.dumps({
        "initial_score": report.initial_score,
        "final_score": report.final_score,
        "risk_passed": report.risk_passed,
        "card_score": report.card_score,
        "card_passed": report.card_passed,
        "human_issues": list(report.human_issues),
        "bench": bench,
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
