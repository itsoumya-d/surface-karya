"""Run the combined surface-karya + gcp-workspace-identity-governor gate."""

from __future__ import annotations

import argparse
import importlib.util
import json
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_FIXTURE = HERE / "fixtures" / "surface_governance_cases.json"


def _load_adapter() -> Any:
    spec = importlib.util.spec_from_file_location("gcp_gov_adapter", HERE / "adapter.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Gate agent UI surfaces on surface-karya and gcp-workspace-identity-governor."
    )
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--governor-dir", type=Path, default=None)
    args = parser.parse_args()

    adapter = _load_adapter()
    gov_dir = adapter.resolve_governor_dir(args.governor_dir)
    cases = json.loads(args.fixtures.read_text(encoding="utf-8"))["cases"]

    t0 = time.perf_counter()
    results = [adapter.evaluate_combined_surface(case, governor_dir=gov_dir) for case in cases]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    matched = sum(
        1
        for case, res in zip(cases, results)
        if res["combined_passed"] is bool(case.get("expected_combined_passed"))
    )
    print(
        json.dumps(
            {
                "cases_evaluated": len(results),
                "matched_expected": matched,
                "elapsed_ms": elapsed_ms,
                "results": results,
            },
            indent=2,
        )
    )
    return 0 if matched == len(cases) else 2


if __name__ == "__main__":
    raise SystemExit(main())
