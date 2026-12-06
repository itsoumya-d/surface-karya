"""Runnable CLI example combining surface-karya with document-control-api."""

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

from adapter import build_verified_document_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Search controlled documents via document-control-api and verify UI table output.")
    parser.add_argument("--fixture", type=Path, default=THIS_DIR / "fixtures" / "controlled_clauses.json")
    parser.add_argument("--api-url", type=str, default=None, help="Base URL of running document-control-api server")
    parser.add_argument("--api-key", type=str, default=None, help="x-api-key credential for document-control-api")
    parser.add_argument("--doc-api-dir", type=Path, default=None, help="Path to local document-control-api checkout")
    args = parser.parse_args(argv)
    result = build_verified_document_surface(
        args.fixture,
        api_url=args.api_url,
        api_key=args.api_key,
        doc_api_dir=args.doc_api_dir,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
