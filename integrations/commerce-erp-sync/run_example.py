"""Single-command runner gating order approvals across surface-karya and commerce-erp-sync."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CASES = HERE / "fixtures" / "order_cases.json"


def _load_adapter():
    spec = importlib.util.spec_from_file_location("sk_commerce_erp_adapter", HERE / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify surface-karya UI cards with commerce-erp-sync order reconciliation.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--commerce-url", type=str, default=None)
    args = parser.parse_args(argv)
    if not args.cases.is_file():
        print(f"Error: fixture file not found: {args.cases}", file=sys.stderr)
        return 1

    adapter = _load_adapter()
    cases = json.loads(args.cases.read_text(encoding="utf-8")).get("cases") or []
    t0 = time.perf_counter()
    results, ui_matched, combined_matched = [], 0, 0
    for case in cases:
        verdict = adapter.evaluate_commerce_surface_case(case, commerce_url=args.commerce_url)
        expected = int(case.get("expected_exit", 0))
        if (0 if verdict["surface_passed"] else 2) == expected:
            ui_matched += 1
        if verdict["exit_code"] == expected:
            combined_matched += 1
        results.append(verdict)
    print(json.dumps({"cases_evaluated": len(results), "ui_only_matched": ui_matched, "combined_matched": combined_matched, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2), "results": results}, indent=2))
    return 0 if combined_matched == len(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
