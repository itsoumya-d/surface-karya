"""Runnable CLI example combining surface-karya with llm-control-plane."""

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

from adapter import build_verified_governance_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate an LLM gateway JSON envelope via llm-control-plane CLI and verify the UI card."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=THIS_DIR / "fixtures" / "sample_gateway_output.json",
        help="Path to gateway envelope JSON fixture",
    )
    parser.add_argument(
        "--control-plane-dir",
        type=Path,
        default=None,
        help="Optional local path to llm-control-plane checkout",
    )
    args = parser.parse_args(argv)
    result = build_verified_governance_surface(args.fixture, control_plane_dir=args.control_plane_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
