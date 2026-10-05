"""Regenerate the setup table in docs/SCANNER_CATALOG.md from backend.setups.SETUPS.

The registry (backend/setups.py) is the single source of truth. This script
never invents facts: every column comes straight from a SetupDefinition
field. Run it after adding, removing or renaming a setup:

    python tools/generate_setup_catalog.py --write

Without --write it prints the generated table and exits 1 if the file on
disk differs (used by tests/test_docs_generated.py so drift fails CI-style,
the same way tests/test_setup_catalog.py already catches configs/setups.json
drift).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.setups import ALL_TF, SETUPS  # noqa: E402

CATALOG = ROOT / "docs" / "SCANNER_CATALOG.md"
BEGIN = "<!-- BEGIN GENERATED SETUP CATALOG (tools/generate_setup_catalog.py) -->"
END = "<!-- END GENERATED SETUP CATALOG -->"


def timeframe_label(timeframes: tuple[str, ...]) -> str:
    return "All" if tuple(timeframes) == ALL_TF else ", ".join(timeframes)


def build_table() -> str:
    header = "| Setup | Category | Direction | Timeframes | Purpose |\n|---|---|---:|---|---|"
    rows = [header]
    for setup in SETUPS.values():
        purpose = setup.description.replace("|", "/").strip()
        rows.append(f"| {setup.display_name} | {setup.category} | {setup.directional.title()} | {timeframe_label(setup.supported_timeframes)} | {purpose} |")
    count_line = f"\n{len(SETUPS)} setups, generated from `backend/setups.py` (`SETUPS`). Do not hand-edit the table between the markers below; run `python tools/generate_setup_catalog.py --write`.\n"
    return count_line + "\n".join(rows)


def render(existing: str) -> str:
    table = build_table()
    block = f"{BEGIN}\n{table}\n{END}"
    if BEGIN in existing and END in existing:
        before = existing[: existing.index(BEGIN)]
        after = existing[existing.index(END) + len(END):]
        return before + block + after
    raise ValueError(f"{CATALOG} is missing the {BEGIN!r} / {END!r} markers")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    current = CATALOG.read_text(encoding="utf-8")
    updated = render(current)
    if args.write:
        if updated != current:
            CATALOG.write_text(updated, encoding="utf-8", newline="\n")
            print(f"wrote {CATALOG} ({len(SETUPS)} setups)")
        else:
            print(f"{CATALOG} already current ({len(SETUPS)} setups)")
        return 0
    if updated != current:
        print(f"STALE: {CATALOG} does not match the registry. Run with --write.")
        return 1
    print(f"current: {len(SETUPS)} setups")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
