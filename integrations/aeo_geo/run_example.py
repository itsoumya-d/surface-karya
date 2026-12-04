"""Runnable CLI example combining surface-karya with aeo_geo."""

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

from adapter import build_verified_seo_compliance_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate document/search compliance via aeo_geo and verify UI scorecard.")
    parser.add_argument("--fixture", type=Path, default=THIS_DIR / "fixtures" / "sg_doc_audit.json")
    parser.add_argument("--aeo-geo-dir", type=Path, default=None, help="Path to local aeo_geo checkout")
    args = parser.parse_args(argv)
    result = build_verified_seo_compliance_surface(args.fixture, aeo_geo_dir=args.aeo_geo_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
