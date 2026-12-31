"""Run the surface-karya x intercoll-repayment-ops compliance governance example end to end."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _load_adapter():
    spec = importlib.util.spec_from_file_location("intercoll_adapter", HERE / "adapter.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["intercoll_adapter"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    parser = argparse.ArgumentParser(description="Run intercoll-repayment-ops governance check")
    parser.add_argument("--ops-dir", type=Path, help="Path to intercoll-repayment-ops checkout")
    parser.add_argument("--fixtures", type=Path, default=HERE / "fixtures" / "repayment_cases.json")
    args = parser.parse_args()

    adapter = _load_adapter()
    data = json.loads(args.fixtures.read_text(encoding="utf-8"))
    report = adapter.run_repayment_governance_check(data, ops_dir=args.ops_dir)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["matched"] == report["total"] and report["all_cards_verified"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
