"""Runnable CLI example combining surface-karya with peervault."""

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

from adapter import build_verified_media_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pipe WebRTC media chunks through peervault and verify the Generative UI telemetry card."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=THIS_DIR / "fixtures" / "media_session_batch.json",
        help="Path to media chunk session fixture JSON",
    )
    parser.add_argument(
        "--peervault-dir",
        type=Path,
        default=None,
        help="Optional local path to peervault checkout containing sdk/dist/index.mjs",
    )
    args = parser.parse_args(argv)
    result = build_verified_media_surface(args.fixture, peervault_dir=args.peervault_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["verification"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
