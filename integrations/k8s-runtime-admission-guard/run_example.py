"""Runnable CLI example combining surface-karya with k8s-runtime-admission-guard."""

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

from adapter import build_verified_deployment_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate a Kubernetes workload via k8s-runtime-admission-guard and verify the UI envelope."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=THIS_DIR / "fixtures" / "admission_sample.json",
        help="Path to AdmissionReview fixture JSON",
    )
    parser.add_argument(
        "--guard-dir",
        type=Path,
        default=None,
        help="Optional local path to k8s-runtime-admission-guard checkout",
    )
    args = parser.parse_args(argv)
    result = build_verified_deployment_surface(args.fixture, guard_dir=args.guard_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
