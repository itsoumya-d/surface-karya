"""Runnable CLI example combining surface-karya with settlement-ledger-core."""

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

from adapter import build_verified_settlement_surface


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Commit a settlement batch via settlement-ledger-core and verify its surface-karya UI envelope."
    )
    parser.add_argument(
        "--fixture",
        type=Path,
        default=THIS_DIR / "fixtures" / "settlement_batch.json",
        help="Path to settlement batch fixture JSON",
    )
    parser.add_argument(
        "--ledger-dir",
        type=Path,
        default=None,
        help="Optional local path to settlement-ledger-core checkout",
    )
    args = parser.parse_args(argv)
    result = build_verified_settlement_surface(args.fixture, ledger_dir=args.ledger_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    props = result["surface"]["props"]
    ok = result["verification"]["passed"] and props["trial_balance_net"] == 0 and bool(props["chain_valid"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
