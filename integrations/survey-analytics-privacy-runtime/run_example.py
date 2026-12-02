"""Runnable CLI example combining surface-karya with survey-analytics-privacy-runtime."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Optional

THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from adapter import build_verified_analytics_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate survey cohort k-anonymity via survey-analytics-privacy-runtime and verify UI envelope."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=THIS_DIR / "fixtures" / "cohort_sample.json",
        help="Path to survey cohort fixture JSON",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=None,
        help="Optional local path to survey-analytics-privacy-runtime checkout",
    )
    args = parser.parse_args(argv)
    result = build_verified_analytics_surface(args.fixture, runtime_dir=args.runtime_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
