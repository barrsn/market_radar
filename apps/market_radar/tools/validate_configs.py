"""Validates everything under `configs/` against backend/config_contract.py.

    python tools/validate_configs.py          # PASS/FAIL summary
    python tools/validate_configs.py --quiet  # exit code only

Run by verify.ps1, so a config mistake fails the release check rather than the app.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config_contract import validate_configs  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="print nothing; use the exit code")
    args = parser.parse_args()

    errors = validate_configs(ROOT)
    if errors:
        if not args.quiet:
            print(f"FAIL {len(errors)} configuration problem(s):")
            for error in errors:
                print(f"  - {error}")
        return 1
    if not args.quiet:
        print("PASS configs/app.json and configs/universes.json satisfy the configuration contract")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
